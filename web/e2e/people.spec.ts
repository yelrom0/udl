import { type APIRequestContext, expect, type Page, type Playwright, test } from "@playwright/test";
import {
	API_KEY,
	acceptPasswordInvite,
	addVirtualAuthenticator,
	gotoWorkspace,
	hub,
	makeInvite,
	SIGNED_OUT,
	section,
	seedProject,
	signOut,
	totp,
	unconfirmSessions,
	unique,
} from "./helpers";

/**
 * 32.4's people pages, on a real hub: a second `udl serve --hub` that the Playwright config
 * starts beside the main harness, with invitations made through the hub's own operation.
 * The tests run in both themes (the light and dark projects).
 */

test.use({ storageState: SIGNED_OUT });

/** The members table's row for `handle`, turning its pages until the row is on the one shown. */
async function memberRow(page: Page, handle: string) {
	const row = page.locator("tr").filter({ hasText: handle });
	const pager = page.getByRole("navigation", { name: "Pages" });
	await expect(row.or(pager).first()).toBeVisible();
	for (let turn = 0; turn < 100; turn += 1) {
		if ((await row.count()) > 0) {
			return row;
		}
		if ((await pager.count()) === 0) {
			break;
		}
		const next = pager.getByRole("button", { name: "Next" });
		if (await next.isDisabled()) {
			break;
		}
		const before = await pager.textContent();
		await next.click();
		await expect.poll(async () => (await pager.textContent()) !== before).toBe(true);
	}
	return row;
}

async function readRecoveryCodes(page: Page): Promise<string[]> {
	const list = page.getByRole("list", { name: "Recovery codes" });
	await expect(list).toBeVisible();
	await expect(page.getByRole("button", { name: "Copy" })).toBeVisible();
	await expect(page.getByRole("button", { name: "Download" })).toBeVisible();
	const codes = await list.getByRole("listitem").allTextContents();
	expect(codes.length).toBeGreaterThan(0);
	await page.getByRole("button", { name: "I've saved my recovery codes" }).click();
	return codes;
}

/** Make a passkey-only account through an invitation, landing signed in on Account. */
async function acceptPasskeyInvite(
	page: Page,
	handle: string,
	name = "Passkey User",
	options: { freshAuthenticator?: boolean } = {},
): Promise<void> {
	const { url } = hub();
	const { token } = await makeInvite(`${handle}@example.com`);
	await gotoWorkspace(page, `${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	// (Chrome allows one internal virtual authenticator per browser; it keeps every passkey.)
	if (options.freshAuthenticator !== false) {
		await addVirtualAuthenticator(page);
	}
	await page.getByLabel("Handle").fill(handle);
	await page.getByLabel("Name").fill(name);
	await page.getByRole("button", { name: "Use a passkey (recommended)" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	await expect(page.getByText(`@${handle}`)).toBeVisible();
}

/** Click "Add a password" and confirm it's you with the passkey, returning the new secret. */
async function startAddingPassword(page: Page): Promise<string> {
	// (An old sign-in is asked to confirm it's you; a fresh one is already confirmed.)
	await unconfirmSessions();
	const passwordCard = section(page, "Password");
	await passwordCard.getByRole("button", { name: "Add a password" }).click();
	const dialog = page.getByRole("dialog");
	await expect(dialog).toContainText("Confirm it's you");
	await dialog.getByRole("button", { name: "Use a passkey" }).click();
	await expect(passwordCard.getByRole("img", { name: /QR code for/ })).toBeVisible();
	const secret = ((await passwordCard.locator("code").first().textContent()) ?? "").trim();
	expect(secret).not.toBe("");
	return secret;
}

function dayAfter(days: number): string {
	const date = new Date();
	date.setDate(date.getDate() + days);
	return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(
		date.getDate(),
	).padStart(2, "0")}`;
}

/** Go to Account as a person does: the main menu's Settings, then Account in Settings' list. */
async function openAccountThroughSettings(page: Page): Promise<void> {
	await page.locator(".drawer-side").getByRole("link", { name: "Settings", exact: true }).click();
	const details = page.locator("details");
	if (await details.isVisible()) {
		await details.locator("summary").click();
	}
	await page
		.getByRole("navigation", { name: "Settings" })
		.getByRole("link", { name: "Account", exact: true })
		.click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
}

async function signInThroughApi(
	playwright: Playwright,
	url: string,
	data: { user: string; password: string; code: string },
): Promise<APIRequestContext> {
	const context = await playwright.request.newContext({
		baseURL: url,
		extraHTTPHeaders: { "X-UDL-CSRF": "1", Origin: url },
	});
	const signedIn = await context.post("/auth/sign-in", { data });
	expect(signedIn.status(), await signedIn.text()).toBe(200);
	expect((await context.get("/auth/account")).status()).toBe(200);
	return context;
}

test("accepts a password invitation, signs out and in, replaces the second factor and revokes a session", async ({
	page,
	playwright,
}) => {
	const { url } = hub();
	const handle = unique("bob");
	const email = `${handle}@example.com`;
	const password = "correct horse battery";
	const { token } = await makeInvite(email);

	await gotoWorkspace(page, `${url}/ui/invite#${token}`);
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
	// (The account page reads the account before it draws its heading; under a full parallel
	// run that read can take longer than the default five seconds.)
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible({
		timeout: 15_000,
	});
	await expect(page.getByText(`@${handle}`)).toBeVisible();

	await signOut(page);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(codes[0] ?? "");
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	await gotoWorkspace(page, `${url}/ui/account`);
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

	const secondFactor = page
		.locator("section")
		.filter({ has: page.getByRole("heading", { name: "Second factor" }) });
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
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	await gotoWorkspace(page, `${url}/ui/account`);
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

test("an admin gives a person a new way in from the Members page and the link replaces their old sign-in", async ({
	page,
}) => {
	const { url } = hub();
	const target = unique("henry");
	const oldPassword = "correct horse battery";
	const oldCodes = await acceptPasswordInvite(page, target, oldPassword, { name: "Henry" });
	await signOut(page);

	const admin = unique("ivy");
	await acceptPasswordInvite(page, admin, "admin correct horse battery", {
		name: "Ivy",
		role: "admin",
		hubAdmin: true,
	});
	await page.getByRole("link", { name: "Members", exact: true }).click();
	await expect(page.getByRole("heading", { name: "Members", level: 2 })).toBeVisible();
	const resetCard = page.locator("article").filter({
		has: page.getByRole("heading", { name: "Give a person a new way in" }),
	});
	await resetCard.getByLabel("User").fill(target);
	await resetCard.getByRole("button", { name: "Run" }).click();
	await expect(resetCard).toContainText("/ui/reset#");
	const link =
		(await resetCard.locator("dd").filter({ hasText: "/ui/reset#" }).textContent()) ?? "";
	const token = link.trim().split("#")[1] ?? "";
	expect(token.length).toBeGreaterThan(10);

	await signOut(page);
	await gotoWorkspace(page, `${url}/ui/reset#${token}`);
	await expect(page.getByRole("heading", { name: "Reset your sign-in" })).toBeVisible();
	await expect(page).not.toHaveURL(/#/);
	await page.getByRole("button", { name: "Use a password and authenticator app" }).click();
	await expect(page.getByRole("img", { name: /QR code for/ })).toBeVisible();
	const secret = ((await page.locator("code").first().textContent()) ?? "").trim();
	expect(secret).not.toBe("");
	const newPassword = "a new correct horse battery";
	await page.getByLabel("Password").fill(newPassword);
	await page.getByLabel("Code from your authenticator app").fill(totp(secret));
	await page.getByRole("button", { name: "Set a new password" }).click();
	await expect(page.getByRole("heading", { name: "You're in" })).toBeVisible();
	const codes = await readRecoveryCodes(page);
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	await expect(page.getByText(`@${target}`)).toBeVisible();

	await signOut(page);
	await page.getByLabel("Handle or email").fill(target);
	await page.getByLabel("Password").fill(oldPassword);
	await page.getByLabel("Code or recovery code").fill(oldCodes[0] ?? "");
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("alert")).toBeVisible();
	await page.getByLabel("Password").fill(newPassword);
	await page.getByLabel("Code or recovery code").fill(codes[0] ?? "");
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
});

test("a hub admin sets up a security key for somebody else and the key signs them in", async ({
	page,
}) => {
	const { url } = hub();
	const target = unique("jane");
	await acceptPasswordInvite(page, target, "correct horse battery", { name: "Jane" });
	await signOut(page);

	const admin = unique("kate");
	await acceptPasswordInvite(page, admin, "admin correct horse battery", {
		name: "Kate",
		role: "admin",
		hubAdmin: true,
	});
	await page.getByRole("link", { name: "Members", exact: true }).click();
	await expect(page.getByRole("heading", { name: "Members", level: 2 })).toBeVisible();
	await (await memberRow(page, target))
		.getByRole("link", { name: "Set up a security key" })
		.click();
	await expect(
		page.getByRole("heading", { name: `Set up a security key for ${target}` }),
	).toBeVisible();
	await expect(page.getByText(/Whoever holds this key and knows its PIN/)).toBeVisible();

	await addVirtualAuthenticator(page, "usb");
	await page.getByLabel("What is this key called?").fill("Jane's YubiKey");
	await page.getByRole("button", { name: "Set up a security key" }).click();
	await expect(page.getByRole("status")).toContainText(`A security key is set up for ${target}.`);

	await signOut(page);
	await page.getByLabel("Handle or email").fill(target);
	await page.getByRole("button", { name: "Use a passkey" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();

	await page.goto(`${url}/ui/account`);
	const passkeys = section(page, "Passkeys");
	await expect(passkeys.getByText("Jane's YubiKey")).toBeVisible();
	await passkeys.getByRole("button", { name: "Remove passkey Jane's YubiKey" }).click();
	await page.getByRole("dialog").getByRole("button", { name: "Remove passkey" }).click();
	await expect(page.getByText("You removed the passkey you were signed in with.")).toBeVisible();
});

test("an admin whose sign-in is old confirms it's them for a key and a reset link", async ({
	page,
}) => {
	const target = unique("nora");
	await acceptPasswordInvite(page, target, "correct horse battery", { name: "Nora" });
	await signOut(page);
	const admin = unique("olga");
	const adminPassword = "admin correct horse battery";
	const codes = await acceptPasswordInvite(page, admin, adminPassword, {
		name: "Olga",
		role: "admin",
		hubAdmin: true,
	});
	await page.getByRole("link", { name: "Members", exact: true }).click();
	await expect(page.getByRole("heading", { name: "Members", level: 2 })).toBeVisible();
	await unconfirmSessions();
	await (await memberRow(page, target))
		.getByRole("link", { name: "Set up a security key" })
		.click();
	await addVirtualAuthenticator(page, "usb");
	await page.getByLabel("What is this key called?").fill("Nora's YubiKey");
	await page.getByRole("button", { name: "Set up a security key" }).click();
	const dialog = page.getByRole("dialog");
	await expect(dialog).toContainText("Confirm it's you");
	await dialog.getByLabel("Password").fill(adminPassword);
	await dialog.getByLabel("Second-factor code").fill(codes[0] ?? "");
	await dialog.getByRole("button", { name: "Confirm" }).click();
	await expect(page.getByRole("status")).toContainText(`A security key is set up for ${target}.`);

	await unconfirmSessions();
	await page.getByRole("button", { name: "Make a reset link" }).click();
	await expect(dialog).toContainText("Confirm it's you");
	await dialog.getByLabel("Password").fill(adminPassword);
	await dialog.getByLabel("Second-factor code").fill(codes[1] ?? "");
	await dialog.getByRole("button", { name: "Confirm" }).click();
	await expect(page.getByText(`Send this link to ${target}`)).toBeVisible();

	await signOut(page);
	await page.getByLabel("Handle or email").fill(target);
	await page.getByRole("button", { name: "Use a passkey" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	await page.goto(`${hub().url}/ui/account`);
	const passkeys = section(page, "Passkeys");
	await expect(passkeys.getByText("Nora's YubiKey")).toBeVisible();
	await passkeys.getByRole("button", { name: "Remove passkey Nora's YubiKey" }).click();
	await page.getByRole("dialog").getByRole("button", { name: "Remove passkey" }).click();
	await expect(page.getByText("You removed the passkey you were signed in with.")).toBeVisible();
});

test("the people pages fit a phone and work from the keyboard", async ({ page }) => {
	const { url } = hub();
	const handle = unique("dana");
	const { token } = await makeInvite(`${handle}@example.com`);
	await page.setViewportSize({ width: 360, height: 800 });
	await gotoWorkspace(page, `${url}/ui/invite#${token}`);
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
	const { token } = await makeInvite(email);

	await gotoWorkspace(page, `${url}/ui/invite#${token}`);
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
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
});

test("a passkey account protects its only way in, adds another passkey and removes one after asking", async ({
	page,
}) => {
	const { url } = hub();
	const handle = unique("frank");
	const { token } = await makeInvite(`${handle}@example.com`);

	await gotoWorkspace(page, `${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	await addVirtualAuthenticator(page);
	await page.getByLabel("Handle").fill(handle);
	await page.getByLabel("Name").fill("Frank");
	await page.getByRole("button", { name: "Use a passkey (recommended)" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

	const passkeys = section(page, "Passkeys");
	await expect(passkeys.getByText(/only way in/)).toBeVisible();
	await expect(passkeys.getByText(/Add another passkey or a password first/)).toBeVisible();
	await expect(passkeys.getByRole("button", { name: /^Remove passkey / })).toBeDisabled();
	await expect(section(page, "Password").getByText("This account has no password.")).toBeVisible();
	await expect(section(page, "Second factor")).toHaveCount(0);

	await passkeys.getByRole("button", { name: "Rename Passkey" }).click();
	await passkeys.getByLabel("New name for Passkey").fill("1Password");
	await passkeys.getByLabel("New name for Passkey").press("Enter");
	await expect(page.getByText("Passkey renamed.")).toBeVisible();
	await expect(passkeys.getByText("1Password")).toBeVisible();
	await page.reload();
	await expect(section(page, "Passkeys").getByText("1Password")).toBeVisible();

	await addVirtualAuthenticator(page, "usb"); // (another device: this one's passkey is excluded)
	await passkeys.getByLabel("Passkey name").fill("Phone");
	await passkeys.getByRole("button", { name: "Add a passkey" }).click();
	await expect(page.getByText("Passkey added.")).toBeVisible();
	await expect(passkeys.getByRole("button", { name: /^Remove passkey / })).toHaveCount(2);
	await expect(passkeys.getByRole("button", { name: "Remove passkey Phone" })).toBeEnabled();

	await passkeys.getByRole("button", { name: "Remove passkey Phone" }).click();
	const dialog = page.getByRole("dialog");
	await expect(dialog).toContainText("Remove the passkey");
	await dialog.getByRole("button", { name: "Remove passkey" }).click();
	await expect(page.getByText("Passkey removed.")).toBeVisible();
	await expect(passkeys.getByRole("button", { name: /^Remove passkey / })).toHaveCount(1);
});

test("removing the passkey this browser signed in with signs out and the other passkey signs in", async ({
	page,
}) => {
	const { url } = hub();
	const handle = unique("henry");
	const { token } = await makeInvite(`${handle}@example.com`);

	await gotoWorkspace(page, `${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	await addVirtualAuthenticator(page);
	await page.getByLabel("Handle").fill(handle);
	await page.getByLabel("Name").fill("Henry");
	await page.getByRole("button", { name: "Use a passkey (recommended)" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

	const passkeys = section(page, "Passkeys");
	await addVirtualAuthenticator(page, "usb");
	await passkeys.getByLabel("Passkey name").fill("Phone");
	await passkeys.getByRole("button", { name: "Add a passkey" }).click();
	await expect(page.getByText("Passkey added.")).toBeVisible();
	await expect(passkeys.getByRole("button", { name: "Remove passkey" })).toHaveCount(2);

	await passkeys
		.locator("li")
		.filter({ hasNotText: "Phone" })
		.getByRole("button", { name: "Remove passkey" })
		.click();
	const removeDialog = page.getByRole("dialog");
	await expect(removeDialog).toContainText("signs you out of this browser");
	await removeDialog.getByRole("button", { name: "Remove passkey" }).click();
	await expect(page.getByText("Sign in to this hub.")).toBeVisible();
	await expect(
		page.getByText("You removed the passkey you were signed in with. Sign in another way."),
	).toBeVisible();

	await page.getByLabel("Handle or email").fill(handle);
	await page.getByRole("button", { name: "Use a passkey" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
});

test("changes the password, ends other sessions, and ends all others after asking", async ({
	page,
	playwright,
}) => {
	const { url } = hub();
	const handle = unique("grace");
	const password = "correct horse battery";
	const newPassword = "a new correct horse battery";
	const codes = await acceptPasswordInvite(page, handle, password, { name: "Grace" });
	await expect(
		page.getByText("Changing your password signs out your other sessions."),
	).toBeVisible();

	const second = await signInThroughApi(playwright, url, {
		user: handle,
		password,
		code: codes[0] ?? "",
	});
	try {
		await page.reload();
		const sessions = section(page, "Sessions");
		await expect(sessions.locator("li")).toHaveCount(2);

		const passwordCard = section(page, "Password");
		await passwordCard.getByLabel("New password").fill(newPassword);
		await passwordCard.getByRole("button", { name: "Change password" }).click();
		await expect(page.getByText("Password changed. 1 other session ended.")).toBeVisible();
		expect((await second.get("/auth/account")).status()).toBe(401);

		const third = await signInThroughApi(playwright, url, {
			user: handle,
			password: newPassword,
			code: codes[1] ?? "",
		});
		try {
			await page.reload();
			await expect(page.getByText("Recovery codes left: 8")).toBeVisible();
			await expect(sessions.locator("li")).toHaveCount(2);
			await sessions.getByRole("button", { name: "End all other sessions" }).click();
			const dialog = page.getByRole("dialog");
			await expect(dialog).toContainText("End all other sessions?");
			await dialog.getByRole("button", { name: "End others" }).click();
			await expect(page.getByText("Ended 1 other session.")).toBeVisible();
			expect((await third.get("/auth/account")).status()).toBe(401);
		} finally {
			await third.dispose();
		}
	} finally {
		await second.dispose();
	}
});

test("asks to confirm it's you before changing the password, wrong then right", async ({
	page,
}, testInfo) => {
	const handle = unique("iris");
	const password = "correct horse battery";
	const newPassword = "another correct horse battery";
	const codes = await acceptPasswordInvite(page, handle, password, { name: "Iris" });
	await unconfirmSessions();

	const passwordCard = section(page, "Password");
	await passwordCard.getByLabel("New password").fill(newPassword);
	await passwordCard.getByRole("button", { name: "Change password" }).click();
	const dialog = page.getByRole("dialog");
	await expect(dialog).toContainText("Confirm it's you");
	await dialog.getByLabel("Password").fill("not the password");
	await dialog.getByLabel("Second-factor code").fill(codes[0] ?? "");
	await dialog.getByRole("button", { name: "Confirm" }).click();
	await expect(dialog.getByRole("alert")).toContainText("is not right");
	await page.screenshot({ path: testInfo.outputPath("confirm-wrong-password.png") });

	await dialog.getByLabel("Password").fill(password);
	await dialog.getByLabel("Second-factor code").fill(codes[0] ?? "");
	await dialog.getByRole("button", { name: "Confirm" }).click();
	await expect(page.getByText("Password changed.")).toBeVisible();
	await page.screenshot({ path: testInfo.outputPath("password-changed.png") });
});

test("makes a personal token, shows it once, and revokes it after asking", async ({ page }) => {
	const handle = unique("heidi");
	await acceptPasswordInvite(page, handle, "correct horse battery", { name: "Heidi" });
	const tokens = section(page, "Personal tokens");
	await expect(tokens.getByText("No personal tokens yet.")).toBeVisible();

	await tokens.getByLabel("Token name").fill("Laptop");
	await tokens.getByLabel("Read and write").check();
	await tokens.getByLabel("Only these").check();
	await tokens.getByLabel("default").check();
	await tokens.getByLabel("End date").fill(dayAfter(1));
	await tokens.getByRole("button", { name: "Make token" }).click();
	await expect(page.getByText("Token created.")).toBeVisible();
	await expect(page.getByText("Copy this token now. It will not be shown again.")).toBeVisible();
	const shown = tokens.locator(".alert-warning code");
	await expect(shown).toBeVisible();
	const secret = ((await shown.textContent()) ?? "").trim();
	expect(secret.length).toBeGreaterThan(10);

	await page.reload();
	await expect(page.getByText(secret)).toHaveCount(0);
	await expect(tokens.getByText("Laptop")).toBeVisible();
	await expect(tokens.getByText(/default/)).toBeVisible();
	await tokens.getByRole("button", { name: "Revoke token" }).click();
	const dialog = page.getByRole("dialog");
	await expect(dialog).toContainText('Revoke the token "Laptop"');
	await dialog.getByRole("button", { name: "Revoke token" }).click();
	await expect(page.getByText("Token revoked.")).toBeVisible();
	await expect(tokens.getByText("No personal tokens yet.")).toBeVisible();
});

test("an admin invites a person and makes a token from the hub's generated pages, each secret shown once", async ({
	page,
}) => {
	const handle = unique("ada");
	await acceptPasswordInvite(page, handle, "correct horse battery", { name: "Ada", role: "admin" });
	for (const name of ["Members", "Invitations", "Tokens", "Account"]) {
		await expect(page.getByRole("link", { name, exact: true })).toBeVisible();
	}
	await expect(page.getByRole("link", { name: "Hub", exact: true })).toHaveCount(0);

	await page.getByRole("link", { name: "Invitations", exact: true }).click();
	await expect(page.getByRole("heading", { name: "Invitations", level: 2 })).toBeVisible();
	const inviteCard = page.locator("article").filter({
		has: page.getByRole("heading", { name: "Invite somebody" }),
	});
	const invitee = `${unique("new")}@example.com`;
	await inviteCard.getByLabel("Workspace").selectOption("default");
	await inviteCard.getByLabel("Email address").fill(invitee);
	await inviteCard.getByLabel("Role").selectOption("member");
	await inviteCard.getByRole("button", { name: "Run" }).click();
	await expect(inviteCard).toContainText("/ui/invite#");
	const inviteText = (await inviteCard.textContent()) ?? "";
	const inviteSecret = inviteText.split("/ui/invite#")[1]?.split('"')[0] ?? "";
	expect(inviteSecret.length).toBeGreaterThan(10);

	const inviteList = page.locator("article").filter({
		has: page.getByRole("heading", { name: "List a workspace's invitations" }),
	});
	await inviteList.getByLabel("Workspace").selectOption("default");
	await inviteList.getByRole("button", { name: "Run" }).click();
	await expect(inviteList.getByText(invitee)).toBeVisible();
	await page.reload();
	await expect(page.getByText(inviteSecret)).toHaveCount(0);
	const inviteListAgain = page.locator("article").filter({
		has: page.getByRole("heading", { name: "List a workspace's invitations" }),
	});
	await inviteListAgain.getByLabel("Workspace").selectOption("default");
	await inviteListAgain.getByRole("button", { name: "Run" }).click();
	await expect(inviteListAgain).toContainText(invitee);

	await page.getByRole("link", { name: "Tokens", exact: true }).click();
	await expect(page.getByRole("heading", { name: "Tokens", level: 2 })).toBeVisible();
	const tokenCard = page.locator("article").filter({
		has: page.getByRole("heading", { name: "Create a personal token" }),
	});
	await tokenCard.getByLabel("Name").fill("e2e-laptop");
	await tokenCard.getByLabel("read", { exact: true }).check();
	await tokenCard.getByRole("button", { name: "Run" }).click();
	await expect(tokenCard).toContainText("udl_pat_");
	const tokenText = (await tokenCard.textContent()) ?? "";
	const tokenSecret = /udl_pat_[A-Za-z0-9_-]+/.exec(tokenText)?.[0] ?? "";
	expect(tokenSecret.length).toBeGreaterThan(10);
	const tokenList = page.locator("article").filter({
		has: page.getByRole("heading", { name: "List personal tokens" }),
	});
	await tokenList.getByRole("button", { name: "Refresh" }).click();
	await expect(tokenList.getByText("e2e-laptop")).toBeVisible();
	await page.reload();
	await expect(page.getByText(tokenSecret)).toHaveCount(0);
	await expect(
		page.locator("article").filter({
			has: page.getByRole("heading", { name: "List personal tokens" }),
		}),
	).toContainText("e2e-laptop");
	expect(page.url()).not.toContain(tokenSecret);
	expect(page.url()).not.toContain(inviteSecret);
});

test("a member opens Members and sees their workspace's people without a refusal", async ({
	page,
}) => {
	// The members table shows 25 a page, sorted by handle; this handle sorts first.
	const handle = unique("aamiles");
	await acceptPasswordInvite(page, handle, "correct horse battery", { name: "Miles" });
	await page.getByRole("link", { name: "Members", exact: true }).click();
	await expect(page.getByRole("heading", { name: "Members", level: 2 })).toBeVisible();
	await expect(page.getByText("Your role doesn't include this page.")).toHaveCount(0);
	const list = page.locator("article").filter({
		has: page.getByRole("heading", { name: "List a workspace's users" }),
	});
	await expect(list.getByText(handle, { exact: true })).toBeVisible();
	await expect(list.getByLabel("Workspace")).toHaveValue("default");
	await expect(page.getByRole("alert")).toHaveCount(0);
});

test("a member sees Downloads and the other udl pages, and the plugin pages", async ({ page }) => {
	const { url } = hub();
	const handle = unique("mira");
	await acceptPasswordInvite(page, handle, "correct horse battery", { name: "Mira" });
	await expect(page.getByRole("link", { name: "Downloads", exact: true })).toBeVisible();
	await expect(page.getByRole("link", { name: "Board", exact: true })).toBeVisible({
		timeout: 30_000,
	});
	await expect(
		page.locator(".drawer-side").getByRole("link", { name: "Settings", exact: true }),
	).toBeVisible();
	await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
	await openAccountThroughSettings(page);

	await gotoWorkspace(page, `${url}/ui/downloads`);
	await expect(page.getByRole("heading", { level: 1, name: "Downloads" })).toBeVisible();
	await gotoWorkspace(page, `${url}/ui/events`);
	await expect(page.getByRole("heading", { level: 1, name: "Events" })).toBeVisible();
	await gotoWorkspace(page, `${url}/ui/p/orch/agents`);
	await expect(
		page.locator(".udl-plugin-slot").getByRole("heading", { name: "Agents" }),
	).toBeVisible();

	// (A phone's width: the page fits, and the drawer still lists their pages.)
	await page.setViewportSize({ width: 360, height: 800 });
	await gotoWorkspace(page, `${url}/ui/downloads`);
	await expect(page.getByRole("heading", { level: 1, name: "Downloads" })).toBeVisible();
	expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
		true,
	);
	await page.getByRole("button", { name: "Menu" }).click();
	await expect(page.getByRole("link", { name: "Downloads", exact: true })).toBeVisible();
	await expect(page.getByRole("link", { name: "Board", exact: true })).toBeVisible();
	await expect(
		page.locator(".drawer-side").getByRole("link", { name: "Settings", exact: true }),
	).toBeVisible();
	await openAccountThroughSettings(page);
});

test("a guest on one project sees that project's board and none of another", async ({ page }) => {
	const { url } = hub();
	const handle = unique("gina");
	await seedProject(page, url, "default", "alpha", "a1", "Alpha screens", "Alpha work", handle);
	await seedProject(page, url, "default", "beta", "b1", "Beta screens", "Beta work");
	const key = { "X-API-Key": API_KEY, "X-UDL-Workspace": "default" };
	for (const [project, repo, command] of [
		["alpha", "alpha-repo", "alpha-check"],
		["beta", "beta-repo", "beta-check"],
	] as const) {
		const madeRepo = await page.request.post(`${url}/plugins/orch/set_repo`, {
			headers: key,
			data: { project, name: repo, github: `acme/${repo}`, account: "github:work" },
		});
		expect(madeRepo.ok(), await madeRepo.text()).toBe(true);
		const madeGuard = await page.request.post(`${url}/plugins/orch/set_guard`, {
			headers: key,
			data: { project, repo, name: "gate", guard: { command: ["make", command] } },
		});
		expect(madeGuard.ok(), await madeGuard.text()).toBe(true);
	}
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Gina",
		role: "guest",
	});

	await expect(
		page.locator(".drawer-side").getByRole("link", { name: "Settings", exact: true }),
	).toBeVisible();
	await expect(page.getByRole("link", { name: "Downloads", exact: true })).toHaveCount(0);
	await expect(page.getByRole("link", { name: "Board", exact: true })).toBeVisible({
		timeout: 30_000,
	});
	await page.locator(".drawer-side").getByRole("link", { name: "Settings", exact: true }).click();
	const guestSettings = page.getByRole("navigation", { name: "Settings" });
	await expect(guestSettings.getByRole("link")).toHaveText(["Account", "Tokens", "Guards"]);
	await expect(guestSettings.getByRole("link", { name: "Account", exact: true })).toBeVisible();
	await guestSettings.getByRole("link", { name: "Account", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

	await gotoWorkspace(page, `${url}/ui/p/orch/board?project=alpha`);
	await expect(page.getByRole("heading", { level: 1, name: "Board" })).toBeVisible();
	await expect(page.getByText("Alpha work")).toBeVisible();
	await expect(page.getByText("Beta work")).toHaveCount(0);

	await gotoWorkspace(page, `${url}/ui/p/orch/board?project=beta`);
	await expect(
		page.getByText(/That project isn't available\. Choose another project\./),
	).toBeVisible();
	await expect(page.getByText("Beta work")).toHaveCount(0);

	await gotoWorkspace(page, `${url}/ui/p/orch/guards?project=alpha`);
	await expect(page.getByText("alpha-check")).toBeVisible();
	await expect(page.getByText("beta-check")).toHaveCount(0);
	await expect(page.getByText("beta-repo")).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Add guard", exact: true })).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Edit", exact: true })).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Switch gate off", exact: true })).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Remove", exact: true })).toHaveCount(0);
	const headers = { "X-UDL-CSRF": "1", Origin: url };
	const listBeta = await page.request.post(`${url}/plugins/orch/list_guards`, {
		headers,
		data: { project: "beta" },
	});
	const listNone = await page.request.post(`${url}/plugins/orch/list_guards`, {
		headers,
		data: { project: "nope" },
	});
	expect(listBeta.status()).toBe(listNone.status());
	expect(await listBeta.text()).toBe(await listNone.text());
	const listBetaRepo = await page.request.post(`${url}/plugins/orch/list_guards`, {
		headers,
		data: { project: "beta", repo: "beta-repo" },
	});
	const listNoneRepo = await page.request.post(`${url}/plugins/orch/list_guards`, {
		headers,
		data: { project: "nope", repo: "beta-repo" },
	});
	expect(listBetaRepo.status()).toBe(listNoneRepo.status());
	expect(await listBetaRepo.text()).toBe(await listNoneRepo.text());
	for (const [name, data] of [
		[
			"set_guard",
			{ project: "alpha", repo: "alpha-repo", name: "x", guard: { command: ["true"] } },
		],
		["remove_guard", { project: "alpha", repo: "alpha-repo", name: "gate" }],
		["run_checks", { project: "alpha", key: "a1.1", check: "gate" }],
	] as const) {
		const refused = await page.request.post(`${url}/plugins/orch/${name}`, { headers, data });
		expect(refused.status(), name).toBe(403);
	}

	await gotoWorkspace(page, `${url}/ui/downloads`);
	await expect(page.getByText("Your role doesn't include this page.")).toBeVisible();
	await expect(
		page.locator(".drawer-side").getByRole("link", { name: "Settings", exact: true }),
	).toBeVisible();

	// (A phone's width: the board fits, and only their project's page is in the drawer.)
	await page.setViewportSize({ width: 360, height: 800 });
	await gotoWorkspace(page, `${url}/ui/p/orch/board?project=alpha`);
	await expect(page.getByText("Alpha work")).toBeVisible();
	expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
		true,
	);
	await page.getByRole("button", { name: "Menu" }).click();
	const drawer = page.locator(".drawer-side");
	await expect(drawer.getByRole("link", { name: "Board", exact: true })).toBeVisible();
	await expect(drawer.getByRole("link", { name: "Settings", exact: true })).toBeVisible();
	await expect(drawer.getByRole("link", { name: "Downloads", exact: true })).toHaveCount(0);
	await drawer.getByRole("link", { name: "Settings", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	const phoneDetails = page.locator("details");
	await expect(phoneDetails).toBeVisible();
	await phoneDetails.locator("summary").click();
	const phoneSettings = page.getByRole("navigation", { name: "Settings" });
	await expect(phoneSettings.getByRole("link")).toHaveText(["Account", "Tokens", "Guards"]);
	await expect(phoneSettings.getByRole("link", { name: "Account", exact: true })).toBeVisible();
	await phoneSettings.getByRole("link", { name: "Account", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
});

test("an invalid invitation shows the server's words and no form", async ({ page }) => {
	const { url } = hub();
	await gotoWorkspace(page, `${url}/ui/invite#not-a-real-invitation`);
	await expect(page).not.toHaveURL(/#/);
	await expect(page.getByRole("alert")).toBeVisible();
	await expect(page.getByRole("alert")).not.toHaveText("");
	await expect(page.getByLabel("Handle")).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Use a passkey (recommended)" })).toHaveCount(0);
});

test("the hub's API key has no account page", async ({ page }) => {
	const { url } = hub();
	await gotoWorkspace(page, `${url}/ui/login`);
	await page.getByRole("button", { name: "Sign in as the hub's owner" }).click();
	await page.getByLabel("API key").fill(API_KEY);
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	await gotoWorkspace(page, `${url}/ui/account`);
	await expect(page.getByText(/signed in with this hub's API key/)).toBeVisible();
	await expect(page.getByRole("link", { name: "Account", exact: true })).toHaveCount(0);
});

test("a passkey-only person adds a password at 1280 and 360 and signs in with it", async ({
	page,
}) => {
	const leave = async () => {
		if (!(await page.getByRole("button", { name: "Sign out" }).isVisible())) {
			await page.getByRole("button", { name: "Menu" }).click();
		}
		await signOut(page);
	};
	for (const width of [1280, 360]) {
		await page.setViewportSize({ width, height: width === 360 ? 800 : 900 });
		const handle = unique(`add${width}`);
		await acceptPasskeyInvite(page, handle, `Add ${width}`, {
			freshAuthenticator: width === 1280,
		});
		const password = "correct horse battery";
		const passwordCard = section(page, "Password");
		await expect(passwordCard.getByText("This account has no password.")).toBeVisible();
		await expect(passwordCard.getByRole("button", { name: "Add a password" })).toBeVisible();
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
		).toBe(true);

		const secret = await startAddingPassword(page);
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
		).toBe(true);
		await passwordCard.getByLabel("Password", { exact: true }).fill(password);
		await passwordCard.getByLabel("Code from your authenticator app").fill(totp(secret));
		await passwordCard.getByRole("button", { name: "Add password" }).click();

		const list = page.getByRole("list", { name: "Recovery codes" });
		await expect(list).toBeVisible();
		const codes = await list.getByRole("listitem").allTextContents();
		expect(codes.length).toBeGreaterThan(0);
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
		).toBe(true);
		await expect(page.getByText("Password added.")).toBeVisible();
		await page.getByRole("button", { name: "I've saved my recovery codes" }).click();
		await expect(
			section(page, "Password").getByRole("button", { name: "Change password" }),
		).toBeVisible();
		await expect(
			section(page, "Second factor").getByText("Authenticator app is set up."),
		).toBeVisible();
		await expect(section(page, "Passkeys").getByText("Passkey", { exact: true })).toBeVisible();

		// Sign out and back in with the password that was just added.
		await leave();
		await page.getByLabel("Handle or email").fill(handle);
		await page.getByLabel("Password").fill(password);
		await page.getByLabel("Code or recovery code").fill(codes[0] ?? "");
		await page.getByRole("button", { name: "Sign in", exact: true }).click();
		await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
		const { url } = hub();
		await gotoWorkspace(page, `${url}/ui/account`);
		await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
		await expect(section(page, "Passkeys").getByText("Passkey", { exact: true })).toBeVisible();
		await expect(
			section(page, "Second factor").getByText("Authenticator app is set up."),
		).toBeVisible();
		await leave();
	}
});

test("adding a password: a wrong code is refused and stores nothing", async ({ page }) => {
	const handle = unique("wrongcode");
	await acceptPasskeyInvite(page, handle, "Wrong Code");
	const secret = await startAddingPassword(page);
	const code = totp(secret);
	const wrong = code === "000000" ? "111111" : "000000";
	const passwordCard = section(page, "Password");
	await passwordCard.getByLabel("Password", { exact: true }).fill("correct horse battery");
	await passwordCard.getByLabel("Code from your authenticator app").fill(wrong);
	await passwordCard.getByRole("button", { name: "Add password" }).click();
	await expect(page.getByRole("alert").filter({ hasText: /not valid/ })).toBeVisible();
	await expect(page.getByRole("list", { name: "Recovery codes" })).toHaveCount(0);

	await page.reload();
	await expect(section(page, "Password").getByText("This account has no password.")).toBeVisible();
	await expect(
		section(page, "Password").getByRole("button", { name: "Add a password" }),
	).toBeVisible();
	await expect(section(page, "Second factor")).toHaveCount(0);
	await signOut(page);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill("correct horse battery");
	await page.getByLabel("Code or recovery code").fill(totp(secret));
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("alert")).toContainText("not right");
});

test("adding a password: a weak password is refused before anything is stored", async ({
	page,
}) => {
	const handle = unique("weakpw");
	await acceptPasskeyInvite(page, handle, "Weak Password");
	const secret = await startAddingPassword(page);
	const passwordCard = section(page, "Password");
	await passwordCard.getByLabel("Password", { exact: true }).fill("short");
	await passwordCard.getByLabel("Code from your authenticator app").fill(totp(secret));
	await passwordCard.getByRole("button", { name: "Add password" }).click();
	await expect(page.getByText("Use at least 8 characters for the password.")).toBeVisible();
	await expect(page.getByRole("list", { name: "Recovery codes" })).toHaveCount(0);

	await page.reload();
	await expect(section(page, "Password").getByText("This account has no password.")).toBeVisible();
	await expect(section(page, "Second factor")).toHaveCount(0);
});

test("adding a password: stopping halfway stores nothing and the passkey still works", async ({
	page,
}) => {
	const handle = unique("halfway");
	await acceptPasskeyInvite(page, handle, "Halfway");
	const secret = await startAddingPassword(page);
	const passwordCard = section(page, "Password");
	await passwordCard.getByLabel("Password", { exact: true }).fill("correct horse battery");
	await passwordCard.getByLabel("Code from your authenticator app").fill(totp(secret));
	await passwordCard.getByRole("button", { name: "Cancel" }).click();
	await expect(passwordCard.getByRole("button", { name: "Add a password" })).toBeVisible();
	await expect(passwordCard.getByRole("img", { name: /QR code for/ })).toHaveCount(0);

	await page.reload();
	await expect(section(page, "Password").getByText("This account has no password.")).toBeVisible();
	await expect(section(page, "Second factor")).toHaveCount(0);
	await signOut(page);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByRole("button", { name: "Use a passkey" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
});

test("an account that already has a password is not offered Add a password", async ({ page }) => {
	const handle = unique("haspw");
	await acceptPasswordInvite(page, handle, "correct horse battery", { name: "Has Password" });
	const passwordCard = section(page, "Password");
	await expect(passwordCard.getByRole("button", { name: "Change password" })).toBeVisible();
	await expect(passwordCard.getByRole("button", { name: "Add a password" })).toHaveCount(0);
	await expect(page.getByRole("button", { name: "Add a password" })).toHaveCount(0);
	await expect(
		section(page, "Second factor").getByText("Authenticator app is set up."),
	).toBeVisible();
});

test("the login and account pages fit a phone", async ({ page }) => {
	const { url } = hub();
	await page.setViewportSize({ width: 360, height: 800 });
	await gotoWorkspace(page, `${url}/ui/login`);
	await expect(page.getByLabel("Handle or email")).toBeVisible();
	const fits = async () =>
		page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
	expect(await fits()).toBe(true);
	const handle = unique("ivan");
	await acceptPasswordInvite(page, handle, "correct horse battery", { name: "Ivan" });
	expect(await fits()).toBe(true);
	await expect(section(page, "Personal tokens")).toBeVisible();
});

test("signs in with another device from two browsers at 1280 and 360", async ({
	browser,
	page,
}, testInfo) => {
	test.setTimeout(120_000);
	const { url } = hub();
	const theme = testInfo.project.name;
	const fits = (one: Page) =>
		one.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);
	const shot = async (one: Page, state: string, width: number) => {
		await one.screenshot({ path: `/tmp/opencode/57.11-${state}-${theme}-${width}.png` });
	};
	const leave = async () => {
		if (!(await page.getByRole("button", { name: "Sign out" }).isVisible())) {
			await page.getByRole("button", { name: "Menu" }).click();
		}
		await signOut(page);
	};
	for (const width of [1280, 360]) {
		const height = width === 360 ? 800 : 900;
		await page.setViewportSize({ width, height });
		const handle = unique(`other${width}`);
		await acceptPasskeyInvite(page, handle, `Other ${width}`, {
			freshAuthenticator: width === 1280,
		});
		const waitingContext = await browser.newContext({ viewport: { width, height } });
		const waiting = await waitingContext.newPage();
		try {
			await gotoWorkspace(waiting, `${url}/ui/login`);
			const started = waiting.waitForResponse(
				(response) =>
					response.url().includes("/auth/device/start") && response.request().method() === "POST",
			);
			await waiting.getByRole("button", { name: "Sign in with another device" }).click();
			const startedBody = (await (await started).json()) as {
				link: string;
				code: string;
				number: string;
				url: string;
			};
			await expect(waiting.getByText(startedBody.code)).toBeVisible();
			await expect(waiting.getByText("Or type this code there")).toBeVisible();
			await expect(waiting.getByText("Choose this number on the other device")).toBeVisible();
			await expect(waiting.getByText(startedBody.number, { exact: true })).toBeVisible();
			await expect(
				waiting.getByRole("img", { name: "QR code to sign in with another device" }),
			).toBeVisible();
			expect(await fits(waiting)).toBe(true);
			await shot(waiting, "waiting", width);

			if (width === 1280) {
				// (The link secret is taken out of the address bar and kept nowhere.)
				await unconfirmSessions();
				await page.goto(
					startedBody.url.startsWith("http") ? startedBody.url : `${url}${startedBody.url}`,
				);
				await expect(
					page.getByRole("heading", { level: 2, name: "Sign in with another device" }),
				).toBeVisible();
				await expect(page).not.toHaveURL(/#/);
				const leaked = await page.evaluate((secret) => {
					const held = [
						window.location.href,
						...Array.from(
							{ length: sessionStorage.length },
							(_, at) => sessionStorage.getItem(sessionStorage.key(at) ?? "") ?? "",
						),
						...Array.from(
							{ length: localStorage.length },
							(_, at) => localStorage.getItem(localStorage.key(at) ?? "") ?? "",
						),
					];
					return held.some((value) => value.includes(secret));
				}, startedBody.link);
				expect(leaked).toBe(false);
				await expect(page.getByText("Chrome on Linux")).toBeVisible();
				await expect(page.getByText("127.0.0.1")).toBeVisible();
				await expect(
					page.getByText(
						"Go on only if you are signing in yourself right now. udl never sends you such a link.",
					),
				).toBeVisible();
				await expect(page.getByText("Which number does the other device show?")).toBeVisible();
				expect(await fits(page)).toBe(true);
				await shot(page, "approve", width);
				await page.getByRole("button", { name: startedBody.number, exact: true }).click();
				const dialog = page.getByRole("dialog");
				await expect(dialog).toContainText("Confirm it's you");
				await dialog.getByRole("button", { name: "Use a passkey" }).click();
			} else {
				await gotoWorkspace(page, `${url}/ui/account`);
				await page.getByRole("button", { name: "Sign in another device" }).click();
				await expect(
					page.getByRole("heading", { level: 2, name: "Sign in with another device" }),
				).toBeVisible();
				expect(await fits(page)).toBe(true);
				const wrong = startedBody.code === "AAAA-AAAA" ? "BBBB-BBBB" : "AAAA-AAAA";
				await page.getByLabel("Code shown on the other device").fill(wrong);
				await page.getByRole("button", { name: "Continue" }).click();
				await expect(page.getByRole("alert")).toContainText("That code is not right");
				await page.getByLabel("Code shown on the other device").fill(startedBody.code);
				await page.getByRole("button", { name: "Continue" }).click();
				await expect(page.getByText("Chrome on Linux")).toBeVisible();
				await expect(page.getByText("127.0.0.1")).toBeVisible();
				await expect(page.getByText(/Nobody from udl asks you for a code\./)).toBeVisible();
				await shot(page, "approve-code", width);
				await page.getByRole("button", { name: "Approve sign-in" }).click();
			}
			await expect(page.getByText("Chrome on Linux is now signed in.")).toBeVisible();
			await shot(page, "done", width);
			await expect(waiting.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible({
				timeout: 15_000,
			});
			await gotoWorkspace(waiting, `${url}/ui/account`);
			await expect(waiting.getByRole("heading", { level: 1, name: "Account" })).toBeVisible({
				timeout: 15_000,
			});
			await expect(section(waiting, "Sessions").getByText("Chrome on Linux").first()).toBeVisible();
			await expect(
				section(waiting, "Sessions").getByText("signed in with another device").first(),
			).toBeVisible();
			expect(await fits(waiting)).toBe(true);
		} finally {
			await waitingContext.close();
		}
		// A refusal ends the waiting browser with a sentence.
		const refusedContext = await browser.newContext({ viewport: { width, height } });
		const refusedWaiting = await refusedContext.newPage();
		try {
			await gotoWorkspace(refusedWaiting, `${url}/ui/login`);
			const started = refusedWaiting.waitForResponse(
				(response) =>
					response.url().includes("/auth/device/start") && response.request().method() === "POST",
			);
			await refusedWaiting.getByRole("button", { name: "Sign in with another device" }).click();
			const refusedBody = (await (await started).json()) as {
				link: string;
				code: string;
				number: string;
				url: string;
			};
			await gotoWorkspace(page, `${url}/ui/another-device`);
			await page.getByLabel("Code shown on the other device").fill(refusedBody.code);
			await page.getByRole("button", { name: "Continue" }).click();
			await expect(page.getByText("Chrome on Linux")).toBeVisible();
			await page.getByRole("button", { name: "It isn't me" }).click();
			await expect(page.getByText("The sign-in was refused. Nothing was signed in.")).toBeVisible();
			await shot(page, "refused", width);
			await expect(refusedWaiting.getByRole("alert")).toContainText(
				"The sign-in was refused on the other device.",
			);
		} finally {
			await refusedContext.close();
		}
		await gotoWorkspace(page, `${url}/ui/account`);
		await leave();
	}
});
