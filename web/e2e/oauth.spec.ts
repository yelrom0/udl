import { expect, type Page, test } from "@playwright/test";
import {
	acceptPasswordInvite,
	gotoWorkspace,
	hub,
	mcpInitialize,
	registerClient,
	SIGNED_OUT,
	section,
	signOut,
	startAuthorization,
	unique,
} from "./helpers";

/**
 * 32.9-pages: the OAuth consent and device pages on the real hub, in both themes, at 360 px and
 * by keyboard; `udl login`'s device code; the account page's Connected programs and Disconnect.
 */

test.use({ storageState: SIGNED_OUT });

async function signIn(page: Page, handle: string, password: string, code: string): Promise<void> {
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(code);
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
}

function fits(page: Page): Promise<boolean> {
	return page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
}

async function pressByKeyboard(page: Page, name: string): Promise<void> {
	const button = page.getByRole("button", { name, exact: true });
	await button.focus();
	await page.keyboard.press("Enter");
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
	await gotoWorkspace(page, `${url}/ui/authorize#${requestId}`);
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
	await expect(page.getByRole("heading", { name: "Where is Test app running?" })).toBeVisible();
	expect(page.url()).not.toContain("code=");
	const continueLink = page.getByRole("link", { name: "Continue to Test app" });
	await expect(continueLink).toHaveAttribute("target", "_blank");
	const [opened] = await Promise.all([page.context().waitForEvent("page"), continueLink.click()]);
	await opened.waitForURL(/\/ui\/w\/default\/account\?code=/);
	const returned = new URL(opened.url());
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
		expect((await mcpInitialize(playwright, url, token)).status).toBe(200);

		await gotoWorkspace(page, `${url}/ui/account`);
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
		expect((await mcpInitialize(playwright, url, token)).status).toBe(401);

		const refused = await startAuthorization(playwright, url, clientId, "st-deny");
		await gotoWorkspace(page, `${url}/ui/authorize#${refused.requestId}`);
		await expect(page.getByRole("heading", { name: "Allow Test app to connect?" })).toBeVisible();
		await pressByKeyboard(page, "Don't allow");
		await expect(page.getByRole("heading", { name: "Not allowed" })).toBeVisible();
		await expect(page.getByText("Test app gets no access. You can close this page.")).toBeVisible();
		const refusalLink = page.getByRole("link", { name: "Continue to Test app" });
		const [refusedPage] = await Promise.all([
			page.context().waitForEvent("page"),
			refusalLink.click(),
		]);
		await refusedPage.waitForURL(/\/ui\/w\/default\/account\?/);
		const refusal = new URL(refusedPage.url());
		expect(refusal.searchParams.get("error")).toBe("access_denied");
		expect(refusal.searchParams.get("state")).toBe("st-deny");
	} finally {
		await api.dispose();
	}
});

test("a program on this computer stays on udl with a copyable address that finishes the sign-in, wide and on a phone", async ({
	page,
	playwright,
	context,
}) => {
	const { url } = hub();
	const handle = unique("nina");
	const password = "correct horse battery";
	const codes = await acceptPasswordInvite(page, handle, password);
	await signOut(page);
	await gotoWorkspace(page, `${url}/ui/login`);
	await signIn(page, handle, password, codes[0] ?? "");
	await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
	await gotoWorkspace(page, `${url}/ui/account`);
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	await context.grantPermissions(["clipboard-read", "clipboard-write"]);
	for (const width of [1280, 360]) {
		await page.setViewportSize({ width, height: 800 });
		const redirectUri = `http://localhost:43210/callback`;
		const clientId = await registerClient(playwright, url, { redirectUri });
		const state = `st-copy-${width}`;
		const { requestId, verifier } = await startAuthorization(playwright, url, clientId, state, {
			redirectUri,
		});
		await gotoWorkspace(page, `${url}/ui/`);
		await gotoWorkspace(page, `${url}/ui/authorize#${requestId}`);
		await expect(page.getByRole("heading", { name: "Allow Test app to connect?" })).toBeVisible();
		const historyBefore = await page.evaluate(() => window.history.length);
		await page.getByRole("button", { name: "Allow", exact: true }).click();
		await expect(page.getByRole("heading", { name: "Where is Test app running?" })).toBeVisible();
		const field = page.getByLabel("Address to paste into the terminal");
		const address = await field.inputValue();
		expect(address.startsWith(`${redirectUri}?code=`)).toBe(true);
		expect(page.url()).not.toContain("code=");
		expect(await page.evaluate(() => window.history.length)).toBe(historyBefore);
		const storage = await page.evaluate(() => [
			window.location.href,
			JSON.stringify(window.localStorage),
			JSON.stringify(window.sessionStorage),
		]);
		for (const text of storage) {
			expect(text).not.toContain("code=");
		}
		await expect(page.getByText("On this computer")).toBeVisible();
		await expect(page.getByText("On another computer, for example over SSH")).toBeVisible();
		await expect(page.getByText(/Whoever has this address can connect as you/)).toBeVisible();
		await expect(
			page.getByText(/Did the page not load\? Then Test app runs on another computer/),
		).toBeVisible();
		await expect(page.getByText(/This address works for \d+:\d\d/)).toBeVisible();
		expect(await fits(page)).toBe(true);
		await page.getByRole("button", { name: "Copy", exact: true }).click();
		await expect(page.getByRole("button", { name: "Copied" })).toBeVisible();
		const copied = await page.evaluate(() => navigator.clipboard.readText());
		expect(copied).toBe(address);
		const returned = new URL(copied);
		expect(returned.searchParams.get("state")).toBe(state);
		const code = returned.searchParams.get("code") ?? "";
		expect(code).not.toBe("");
		const api = await playwright.request.newContext({ baseURL: url });
		try {
			const exchanged = await api.post("/oauth/token", {
				form: {
					grant_type: "authorization_code",
					code,
					redirect_uri: redirectUri,
					client_id: clientId,
					code_verifier: verifier,
					resource: `${url}/w/default/mcp`,
				},
			});
			const text = await exchanged.text();
			expect(exchanged.status(), text).toBe(200);
		} finally {
			await api.dispose();
		}
	}
});

test("a guest is refused on the consent page and cannot allow the program", async ({
	page,
	playwright,
}) => {
	const { url } = hub();
	const handle = unique("gina");
	const password = "correct horse battery";
	await acceptPasswordInvite(page, handle, password, { role: "guest" });
	const clientId = await registerClient(playwright, url);
	const { requestId } = await startAuthorization(playwright, url, clientId, "st-guest");
	await gotoWorkspace(page, `${url}/ui/authorize#${requestId}`);
	await expect(page.getByRole("heading", { name: "Allow Test app to connect?" })).toBeVisible();
	await expect(page.getByText(/mcp\.connect/)).toBeVisible();
	await expect(page.getByText(/workspace admin or owner/)).toBeVisible();
	await expect(page.getByRole("button", { name: "Allow", exact: true })).toBeDisabled();
});

test("the account page shows the AI setup, copies it, and lists a new connection without a reload", async ({
	page,
	context,
	playwright,
}) => {
	const { url } = hub();
	const handle = unique("peter");
	const password = "correct horse battery";
	await acceptPasswordInvite(page, handle, password);
	await context.grantPermissions(["clipboard-read", "clipboard-write"]);
	await expect(page.getByRole("heading", { name: "Set up with your AI" })).toBeVisible();
	const prompt = page.getByRole("region", { name: "AI setup prompt" });
	await expect(prompt).toContainText(`${url}/w/default/mcp`);
	await expect(prompt).toContainText("`get_me`");
	await expect(prompt).toContainText(`claude mcp add --transport http udl ${url}/w/default/mcp`);
	await expect(
		page.getByText(/appears under Connected programs on their Account page/),
	).toBeVisible();
	const program = page.getByLabel("Your program");
	await expect(program).toHaveValue("claude-code");
	await program.selectOption("codex");
	await expect(
		page.getByLabel("Codex steps").getByText(`codex mcp add udl --url ${url}/w/default/mcp`),
	).toBeVisible();
	await program.selectOption("claude-code");
	await page.getByRole("button", { name: "Copy prompt" }).click();
	await expect(page.getByRole("button", { name: "Copied" })).toBeVisible();
	expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(
		await prompt.textContent(),
	);
	await page.evaluate(() => {
		window.name = "marker-1";
	});

	const clientId = await registerClient(playwright, url, { name: "my-laptop" });
	const { requestId, verifier } = await startAuthorization(playwright, url, clientId, "st-setup");
	const second = await context.newPage();
	await second.goto(`${url}/ui/authorize#${requestId}`);
	await expect(second.getByRole("heading", { name: "Allow my-laptop to connect?" })).toBeVisible();
	await second.getByRole("button", { name: "Allow", exact: true }).click();
	await expect(second.getByRole("heading", { name: "Where is my-laptop running?" })).toBeVisible();
	const [opened] = await Promise.all([
		second.context().waitForEvent("page"),
		second.getByRole("link", { name: "Continue to my-laptop" }).click(),
	]);
	await opened.waitForURL(/\/ui\/account\?code=/);
	const code = new URL(opened.url()).searchParams.get("code") ?? "";
	expect(code).not.toBe("");
	await opened.close();
	await second.close();
	const tokenRequest = await playwright.request.newContext({ baseURL: url });
	try {
		const exchanged = await tokenRequest.post("/oauth/token", {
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
	} finally {
		await tokenRequest.dispose();
	}
	await page.bringToFront();
	await expect(page.getByText("my-laptop is connected.")).toBeVisible({ timeout: 10_000 });
	await expect(section(page, "Connected programs").getByText("my-laptop")).toBeVisible();
	expect(await page.evaluate(() => window.name)).toBe("marker-1");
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
	await gotoWorkspace(page, `${url}/ui/device`);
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
		await gotoWorkspace(page, `${url}/ui/account`);
		await gotoWorkspace(page, `${url}/ui/device#${denied.user_code}`);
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
