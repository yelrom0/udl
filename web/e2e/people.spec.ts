import { createHmac } from "node:crypto";
import { expect, type Page, test } from "@playwright/test";
import { SIGNED_OUT } from "./helpers";

/**
 * 32.4's people pages, on a real hub: a second `udl serve --hub` that the Playwright config
 * starts beside the main harness, with invitations made in its own records through the
 * control API. The tests run in both themes (the light and dark projects).
 */

test.use({ storageState: SIGNED_OUT });

function hub(): { url: string; controls: string } {
	const port = process.env.UDL_E2E_HUB_PORT;
	const controls = process.env.UDL_E2E_HUB_CONTROLS;
	if (port === undefined || controls === undefined) {
		throw new Error("the harness did not say where the hub is");
	}
	return { url: `http://localhost:${port}`, controls: `http://127.0.0.1:${controls}` };
}

function unique(prefix: string): string {
	return `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1_000_000).toString(36)}`;
}

async function makeInvite(email: string): Promise<string> {
	const { controls } = hub();
	const answer = await fetch(`${controls}/invite`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({ email, workspace: "default", role: "member" }),
	});
	const text = await answer.text();
	expect(answer.status, text).toBe(200);
	const made = JSON.parse(text) as { token: string };
	return made.token;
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

async function addVirtualAuthenticator(page: Page): Promise<void> {
	const cdp = await page.context().newCDPSession(page);
	await cdp.send("WebAuthn.enable");
	await cdp.send("WebAuthn.addVirtualAuthenticator", {
		options: {
			protocol: "ctap2",
			transport: "internal",
			hasResidentKey: true,
			hasUserVerification: true,
			isUserVerified: true,
			automaticPresenceSimulation: true,
		},
	});
}

async function signOut(page: Page): Promise<void> {
	await page.getByRole("button", { name: "Sign out" }).click();
	await expect(page.getByLabel("Handle or email")).toBeVisible();
}

async function readRecoveryCodes(page: Page): Promise<string[]> {
	const list = page.getByRole("list", { name: "Recovery codes" });
	await expect(list).toBeVisible();
	const codes = await list.getByRole("listitem").allTextContents();
	expect(codes.length).toBeGreaterThan(0);
	await page.getByRole("button", { name: "I've saved my recovery codes" }).click();
	return codes;
}

test("accepts a password invitation, signs out and in, replaces the second factor and revokes a session", async ({
	page,
	playwright,
}) => {
	const { url } = hub();
	const handle = unique("bob");
	const email = `${handle}@example.com`;
	const password = "correct horse battery";
	const token = await makeInvite(email);

	await page.goto(`${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	await expect(page).not.toHaveURL(/#/);
	await page.getByLabel("Handle").fill(handle);
	await page.getByLabel("Name").fill("Bob");
	await page.getByRole("button", { name: "Use a password and authenticator app" }).click();
	await expect(page.getByRole("img", { name: /QR code for/ })).toBeVisible();
	const secret = ((await page.locator("code").first().textContent()) ?? "").trim();
	expect(secret).not.toBe("");
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code from your authenticator app").fill(totp(secret));
	await page.getByRole("button", { name: "Create account" }).click();

	await expect(page.getByRole("heading", { name: "You're in" })).toBeVisible();
	const codes = await readRecoveryCodes(page);
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	await expect(page.getByText(`@${handle}`)).toBeVisible();

	await signOut(page);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(codes[0] ?? "");
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

	const secondFactor = page
		.locator("section")
		.filter({ has: page.getByRole("heading", { name: "Second factor" }) });
	await secondFactor.getByLabel("Current code").fill(codes[1] ?? "");
	await secondFactor.getByRole("button", { name: "Replace second factor" }).click();
	await expect(secondFactor.getByLabel("Code from the new authenticator app")).toBeVisible();
	const newSecret = ((await secondFactor.locator("code").first().textContent()) ?? "").trim();
	await secondFactor.getByLabel("Code from the new authenticator app").fill(totp(newSecret));
	await secondFactor.getByRole("button", { name: "Confirm new second factor" }).click();
	await expect(page.getByText("Second factor confirmed.")).toBeVisible();
	const newCodes = await secondFactor
		.getByRole("list", { name: "Recovery codes" })
		.getByRole("listitem")
		.allTextContents();
	await secondFactor.getByRole("button", { name: "I've saved my recovery codes" }).click();
	expect(newCodes.length).toBeGreaterThan(0);

	await signOut(page);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(newCodes[0] ?? "");
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

	const second = await playwright.request.newContext({
		baseURL: url,
		extraHTTPHeaders: { "X-UDL-CSRF": "1", Origin: url },
	});
	try {
		const signedIn = await second.post("/auth/sign-in", {
			data: { user: handle, password, code: newCodes[1] ?? "" },
		});
		expect(signedIn.status(), await signedIn.text()).toBe(200);
		expect((await second.get("/auth/account")).status()).toBe(200);

		await page.reload();
		await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
		const sessions = page
			.locator("section")
			.filter({ has: page.getByRole("heading", { name: "Sessions" }) });
		const others = sessions.locator("li").filter({ hasNotText: "This session" });
		await expect(others).toHaveCount(1);
		await others.getByRole("button", { name: "End session" }).click();
		await page.getByRole("dialog").getByRole("button", { name: "End session" }).click();
		await expect(page.getByText("Session ended.")).toBeVisible();
		expect((await second.get("/auth/account")).status()).toBe(401);
	} finally {
		await second.dispose();
	}
});

test("the people pages fit a phone and work from the keyboard", async ({ page }) => {
	const { url } = hub();
	const handle = unique("dana");
	const token = await makeInvite(`${handle}@example.com`);
	await page.setViewportSize({ width: 360, height: 800 });
	await page.goto(`${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	const fits = async () =>
		page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
	expect(await fits()).toBe(true);

	const tabTo = async (id: string) => {
		for (let press = 0; press < 40; press += 1) {
			await page.keyboard.press("Tab");
			if ((await page.evaluate(() => document.activeElement?.id)) === id) {
				return;
			}
		}
		throw new Error(`could not reach ${id} with Tab`);
	};
	await tabTo("invite-handle");
	await page.keyboard.type(handle);
	expect(await page.getByLabel("Handle").inputValue()).toBe(handle);
	await tabTo("invite-name");
	await page.keyboard.type("Dana");
	expect(await page.getByLabel("Name").inputValue()).toBe("Dana");
	await page.keyboard.press("Tab");
	await page.keyboard.press("Tab");
	expect(await page.evaluate(() => document.activeElement?.textContent?.trim() ?? "")).toBe(
		"Use a password and authenticator app",
	);
	await page.keyboard.press("Enter");
	await expect(page.getByLabel("Password")).toBeVisible();
	expect(await fits()).toBe(true);
});

test("accepts a passkey invitation with a virtual authenticator and signs in with it", async ({
	page,
}) => {
	const { url } = hub();
	const handle = unique("carol");
	const email = `${handle}@example.com`;
	const token = await makeInvite(email);

	await page.goto(`${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	await addVirtualAuthenticator(page);
	await page.getByLabel("Handle").fill(handle);
	await page.getByLabel("Name").fill("Carol");
	await page.getByRole("button", { name: "Use a passkey (recommended)" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	await expect(page.getByText(`@${handle}`)).toBeVisible();

	await signOut(page);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByRole("button", { name: "Use a passkey" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
});
