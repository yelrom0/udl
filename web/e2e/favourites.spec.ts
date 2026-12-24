import { type Browser, expect, type Page, test } from "@playwright/test";
import { acceptPasswordInvite, hub, SIGNED_OUT, unique } from "./helpers";

/**
 * 45.8: the menu's stars keep the hidden entries in the `nav` preference per account. Hide
 * three entries at a wide width and on a phone, in both themes (the config's projects); reload
 * and open a second browser as the same person: the same menu. Another person's menu is
 * untouched.
 */

test.use({ storageState: SIGNED_OUT });

const HIDDEN = ["Sites", "Chains", "Events"];

async function openMenu(page: Page, phone: boolean): Promise<void> {
	if (phone) {
		await page.getByRole("button", { name: "Menu" }).click();
	}
	await expect(page.locator(".drawer-side ul.menu")).toBeVisible();
}

async function signInAgain(
	page: Page,
	url: string,
	handle: string,
	password: string,
	code: string,
) {
	await page.goto(`${url}/ui/login`);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(code);
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
}

async function expectMenuHidden(page: Page, phone: boolean): Promise<void> {
	await openMenu(page, phone);
	const menu = page.locator(".drawer-side ul.menu");
	for (const title of HIDDEN) {
		await expect(menu.getByRole("link", { name: title, exact: true })).toHaveCount(0);
	}
	const more = menu.getByRole("button", { name: /More/ });
	await expect(more).toBeVisible();
	await expect(more).toHaveAttribute("aria-expanded", "false");
	await more.click();
	for (const title of HIDDEN) {
		await expect(menu.getByRole("link", { name: title, exact: true })).toBeVisible();
	}
}

async function expectMenuUntouched(page: Page, phone: boolean): Promise<void> {
	await openMenu(page, phone);
	const menu = page.locator(".drawer-side ul.menu");
	for (const title of HIDDEN) {
		await expect(menu.getByRole("link", { name: title, exact: true })).toBeVisible();
	}
	await expect(menu.getByRole("button", { name: /More/ })).toHaveCount(0);
}

async function hideThree(page: Page, phone: boolean): Promise<void> {
	await openMenu(page, phone);
	await page.locator(".drawer-side ul.menu").getByRole("button", { name: "Edit menu" }).click();
	for (const title of HIDDEN) {
		const saved = page.waitForResponse(
			(response) =>
				response.url().includes("/session/preferences/nav") &&
				response.request().method() === "PUT",
		);
		await page.getByRole("button", { name: `${title} star` }).click();
		expect((await saved).ok()).toBe(true);
	}
	await page.getByRole("button", { name: "Done" }).click();
}

async function scenario(
	page: Page,
	browser: Browser,
	width: number,
	height: number,
): Promise<void> {
	const phone = width < 600;
	await page.setViewportSize({ width, height });
	const { url } = hub();
	const handle = unique("favour");
	const password = "correct horse battery";
	const codes = await acceptPasswordInvite(page, handle, password, { name: "Favour" });
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();

	await hideThree(page, phone);
	await page.reload();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	await expectMenuHidden(page, phone);

	const secondContext = await browser.newContext({ viewport: { width, height } });
	const secondPage = await secondContext.newPage();
	const otherContext = await browser.newContext({ viewport: { width, height } });
	const otherPage = await otherContext.newPage();
	try {
		await signInAgain(secondPage, url, handle, password, codes[0] ?? "");
		await expectMenuHidden(secondPage, phone);

		await acceptPasswordInvite(otherPage, unique("other"), password, { name: "Other" });
		await expect(otherPage.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
		await expectMenuUntouched(otherPage, phone);
	} finally {
		await secondContext.close();
		await otherContext.close();
	}
}

test("hides three entries, keeps them per person, wide and on a phone", async ({
	page,
	browser,
}) => {
	await scenario(page, browser, 1440, 900);
	await scenario(page, browser, 390, 844);
});
