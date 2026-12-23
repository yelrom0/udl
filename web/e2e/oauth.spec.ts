import { createHash, createHmac, randomBytes } from "node:crypto";
import { expect, type Page, type Playwright, test } from "@playwright/test";
import { API_KEY, SIGNED_OUT } from "./helpers";

/**
 * 32.9-pages: the OAuth consent and device pages on the real hub, in both themes, at 360 px and
 * by keyboard; `udl login`'s device code; the account page's Connected programs and Disconnect.
 */

test.use({ storageState: SIGNED_OUT });

const MCP_HEADERS = { Accept: "application/json, text/event-stream" };
const INITIALIZE = {
	jsonrpc: "2.0",
	id: 1,
	method: "initialize",
	params: {
		protocolVersion: "2025-06-18",
		capabilities: {},
		clientInfo: { name: "oauth-e2e", version: "1" },
	},
};

function hub(): { url: string } {
	const port = process.env.UDL_E2E_HUB_PORT;
	if (port === undefined) {
		throw new Error("the harness did not say where the hub is");
	}
	return { url: `http://localhost:${port}` };
}

function unique(prefix: string): string {
	return `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1_000_000).toString(36)}`;
}

function base32(secret: string): Buffer {
	const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
	let bits = 0;
	let value = 0;
	const bytes: number[] = [];
	for (const character of secret.toUpperCase().replace(/=+$/, "")) {
		const index = alphabet.indexOf(character);
		if (index < 0) {
			throw new Error("the secret is not base32");
		}
		value = (value << 5) | index;
		bits += 5;
		if (bits >= 8) {
			bytes.push((value >>> (bits - 8)) & 0xff);
			bits -= 8;
		}
	}
	return Buffer.from(bytes);
}

function totp(secret: string, at = Date.now()): string {
	const counter = Buffer.alloc(8);
	counter.writeBigUInt64BE(BigInt(Math.floor(at / 1000 / 30)));
	const digest = createHmac("sha1", base32(secret)).update(counter).digest();
	const offset = (digest[digest.length - 1] ?? 0) & 0x0f;
	const value =
		(((digest[offset] ?? 0) & 0x7f) << 24) |
		((digest[offset + 1] ?? 0) << 16) |
		((digest[offset + 2] ?? 0) << 8) |
		(digest[offset + 3] ?? 0);
	return String(value % 1_000_000).padStart(6, "0");
}

async function makeInvite(email: string): Promise<string> {
	const { url } = hub();
	const answer = await fetch(`${url}/hub/invites`, {
		method: "POST",
		headers: { "Content-Type": "application/json", "X-API-Key": API_KEY },
		body: JSON.stringify({ email, workspace: "default", role: "member" }),
	});
	const text = await answer.text();
	expect(answer.status, text).toBe(201);
	const made = JSON.parse(text) as { link: string };
	const token = made.link.split("#")[1];
	if (token === undefined) {
		throw new Error("the invitation link has no token");
	}
	return token;
}

async function acceptPasswordInvite(page: Page, handle: string, password: string): Promise<string> {
	const { url } = hub();
	const token = await makeInvite(`${handle}@example.com`);
	await page.goto(`${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	await page.getByLabel("Handle").fill(handle);
	await page.getByLabel("Name").fill("Olga");
	await page.getByRole("button", { name: "Use a password and authenticator app" }).click();
	await expect(page.getByRole("img", { name: /QR code for/ })).toBeVisible();
	const secret = ((await page.locator("code").first().textContent()) ?? "").trim();
	expect(secret).not.toBe("");
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code from your authenticator app").fill(totp(secret));
	await page.getByRole("button", { name: "Create account" }).click();
	await expect(page.getByRole("heading", { name: "You're in" })).toBeVisible();
	const codes = await page
		.getByRole("list", { name: "Recovery codes" })
		.getByRole("listitem")
		.allTextContents();
	expect(codes.length).toBeGreaterThan(0);
	await page.getByRole("button", { name: "I've saved my recovery codes" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	return codes;
}

async function signIn(page: Page, handle: string, password: string, code: string): Promise<void> {
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(code);
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

async function signOut(page: Page): Promise<void> {
	await page.getByRole("button", { name: "Sign out" }).click();
	await expect(page.getByLabel("Handle or email")).toBeVisible();
}

function section(page: Page, title: string) {
	return page.locator("section").filter({ has: page.getByRole("heading", { name: title }) });
}

function fits(page: Page): Promise<boolean> {
	return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
}

async function pressByKeyboard(page: Page, name: string): Promise<void> {
	const button = page.getByRole("button", { name, exact: true });
	await button.focus();
	await page.keyboard.press("Enter");
}

async function registerClient(playwright: Playwright, url: string): Promise<string> {
	const context = await playwright.request.newContext({ baseURL: url, maxRedirects: 0 });
	try {
		const answer = await context.post("/oauth/register", {
			data: {
				client_name: "Test app",
				redirect_uris: [`${url}/ui/account`],
				token_endpoint_auth_method: "none",
			},
		});
		const text = await answer.text();
		expect(answer.status(), text).toBe(201);
		return (JSON.parse(text) as { client_id: string }).client_id;
	} finally {
		await context.dispose();
	}
}

async function startAuthorization(
	playwright: Playwright,
	url: string,
	clientId: string,
	state: string,
): Promise<{ requestId: string; verifier: string }> {
	const context = await playwright.request.newContext({ baseURL: url, maxRedirects: 0 });
	try {
		const verifier = randomBytes(48).toString("base64url");
		const challenge = createHash("sha256").update(verifier).digest("base64url");
		const start = await context.get("/oauth/authorize", {
			params: {
				response_type: "code",
				client_id: clientId,
				redirect_uri: `${url}/ui/account`,
				state,
				code_challenge: challenge,
				code_challenge_method: "S256",
				resource: `${url}/w/default/mcp`,
				scope: "read write",
			},
		});
		expect(start.status()).toBe(302);
		const location = start.headers().location ?? "";
		expect(location.startsWith("/ui/authorize#")).toBe(true);
		return { requestId: location.split("#")[1] ?? "", verifier };
	} finally {
		await context.dispose();
	}
}

async function mcpInitialize(playwright: Playwright, url: string, token: string): Promise<number> {
	const context = await playwright.request.newContext({ baseURL: url });
	try {
		const answer = await context.post("/w/default/mcp", {
			headers: { ...MCP_HEADERS, Authorization: `Bearer ${token}` },
			data: INITIALIZE,
		});
		return answer.status();
	} finally {
		await context.dispose();
	}
}

test("consent allows and refuses a program from signed out at 360px by keyboard, and Disconnect refuses its token", async ({
	page,
	playwright,
}) => {
	const { url } = hub();
	const handle = unique("olga");
	const password = "correct horse battery";
	const codes = await acceptPasswordInvite(page, handle, password);
	await signOut(page);
	const clientId = await registerClient(playwright, url);
	const { requestId, verifier } = await startAuthorization(playwright, url, clientId, "st-allow");

	await page.setViewportSize({ width: 360, height: 800 });
	await page.goto(`${url}/ui/authorize#${requestId}`);
	await expect(page).toHaveURL(/\/ui\/login\?next=/);
	expect(page.url()).not.toContain(requestId);
	await signIn(page, handle, password, codes[0] ?? "");
	await expect(page.getByRole("heading", { name: "Allow Test app to connect?" })).toBeVisible();
	await expect(page).toHaveURL(/\/ui\/authorize$/);
	await expect(page.getByText("The sign-in answer goes to localhost")).toBeVisible();
	await expect(page.getByText("Only allow this if you just started it yourself.")).toBeVisible();
	await expect(
		page.getByText("You can disconnect this program later on your account page."),
	).toBeVisible();
	expect(await fits(page)).toBe(true);
	const storage = await page.evaluate(() => [
		window.location.href,
		JSON.stringify(window.localStorage),
		JSON.stringify(window.sessionStorage),
	]);
	for (const text of storage) {
		expect(text).not.toContain(requestId);
	}

	await pressByKeyboard(page, "Allow");
	await expect(page).toHaveURL(/\/ui\/account\?code=/);
	const returned = new URL(page.url());
	const code = returned.searchParams.get("code") ?? "";
	expect(code).not.toBe("");
	expect(returned.searchParams.get("state")).toBe("st-allow");

	const api = await playwright.request.newContext({ baseURL: url });
	try {
		const exchanged = await api.post("/oauth/token", {
			form: {
				grant_type: "authorization_code",
				code,
				redirect_uri: `${url}/ui/account`,
				client_id: clientId,
				code_verifier: verifier,
				resource: `${url}/w/default/mcp`,
			},
		});
		const text = await exchanged.text();
		expect(exchanged.status(), text).toBe(200);
		const token = (JSON.parse(text) as { access_token: string }).access_token;
		expect(await mcpInitialize(playwright, url, token)).toBe(200);

		await page.goto(`${url}/ui/account`);
		await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
		const connected = section(page, "Connected programs");
		await expect(connected.getByText("Test app")).toBeVisible();
		await expect(connected.getByText(/default · Read and change data/)).toBeVisible();
		await connected.getByRole("button", { name: "Disconnect" }).click();
		const dialog = page.getByRole("dialog");
		await expect(dialog).toContainText('Disconnect the program "Test app"?');
		await dialog.getByRole("button", { name: "Disconnect" }).click();
		await expect(page.getByText("Program disconnected.")).toBeVisible();
		await expect(connected.getByText("No connected programs yet.")).toBeVisible();
		expect(await mcpInitialize(playwright, url, token)).toBe(401);

		const refused = await startAuthorization(playwright, url, clientId, "st-deny");
		await page.goto(`${url}/ui/authorize#${refused.requestId}`);
		await expect(page.getByRole("heading", { name: "Allow Test app to connect?" })).toBeVisible();
		await pressByKeyboard(page, "Don't allow");
		await expect(page).toHaveURL(/\/ui\/account\?/);
		const refusal = new URL(page.url());
		expect(refusal.searchParams.get("error")).toBe("access_denied");
		expect(refusal.searchParams.get("state")).toBe("st-deny");
	} finally {
		await api.dispose();
	}
});

test("device page approves and refuses codes from signed out at 360px by keyboard", async ({
	page,
	playwright,
}) => {
	const { url } = hub();
	const handle = unique("peter");
	const password = "correct horse battery";
	const codes = await acceptPasswordInvite(page, handle, password);
	await signOut(page);

	const start = async (name: string) => {
		const context = await playwright.request.newContext({ baseURL: url });
		try {
			const answer = await context.post("/oauth/device_authorization", {
				form: { client_id: "udl-cli", scope: "read write", name },
			});
			const text = await answer.text();
			expect(answer.status(), text).toBe(200);
			return JSON.parse(text) as { user_code: string; device_code: string };
		} finally {
			await context.dispose();
		}
	};
	const allowed = await start("my-laptop");
	await page.setViewportSize({ width: 360, height: 800 });
	await page.goto(`${url}/ui/device`);
	await expect(page).toHaveURL(/\/ui\/login\?next=/);
	await signIn(page, handle, password, codes[0] ?? "");
	await expect(page.getByRole("heading", { name: "Connect a program" })).toBeVisible();
	await page.getByLabel("Code").focus();
	await page.keyboard.type(allowed.user_code);
	await page.getByRole("button", { name: "Continue" }).click();
	await expect(page.getByRole("heading", { name: "Allow my-laptop to sign in?" })).toBeVisible();
	await expect(page.getByText("Only allow this if this code is on your own screen.")).toBeVisible();
	expect(await fits(page)).toBe(true);
	await pressByKeyboard(page, "Allow");
	await expect(page.getByText("Approved. You can return to the program.")).toBeVisible();
	await expect(page.getByRole("button")).toHaveCount(0);

	const tokenContext = await playwright.request.newContext({ baseURL: url });
	try {
		const answer = await tokenContext.post("/oauth/token", {
			form: {
				grant_type: "urn:ietf:params:oauth:grant-type:device_code",
				device_code: allowed.device_code,
				client_id: "udl-cli",
			},
		});
		const text = await answer.text();
		expect(answer.status(), text).toBe(200);
		const token = (JSON.parse(text) as { access_token: string }).access_token;
		expect(token.startsWith("udl_pat_")).toBe(true);

		const denied = await start("other-box");
		await page.goto(`${url}/ui/account`);
		await page.goto(`${url}/ui/device#${denied.user_code}`);
		await expect(page.getByRole("heading", { name: "Connect a program" })).toBeVisible();
		await expect(page.getByLabel("Code")).toHaveValue("");
		expect(page.url()).not.toContain(denied.user_code);
		await page.getByLabel("Code").fill(denied.user_code);
		await page.getByRole("button", { name: "Continue" }).click();
		await expect(page.getByRole("heading", { name: "Allow other-box to sign in?" })).toBeVisible();
		await pressByKeyboard(page, "Don't allow");
		await expect(page.getByText("Denied. The program was not allowed in.")).toBeVisible();
		const refused = await tokenContext.post("/oauth/token", {
			form: {
				grant_type: "urn:ietf:params:oauth:grant-type:device_code",
				device_code: denied.device_code,
				client_id: "udl-cli",
			},
		});
		expect(refused.status()).toBe(400);
		expect((await refused.json()) as { error: string }).toMatchObject({ error: "access_denied" });
	} finally {
		await tokenContext.dispose();
	}
});
