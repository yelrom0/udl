import { type Browser, expect, type Page, test } from "@playwright/test";
import { acceptPasswordInvite, gotoWorkspace, hub, SIGNED_OUT, unique } from "./helpers";

/**
 * 45.8: the menu's stars keep the hidden entries in the `nav` preference per account. Hide
 * three entries at a wide width and on a phone, in both themes (the config's projects); reload
 * and open a second browser as the same person: the same menu. Another person's menu is
 * untouched.
 */

test.use({ storageState: SIGNED_OUT });

const HIDDEN = ["Sites", "Chains", "Events"];

async function tabTo(page: Page, name: string): Promise<void> {
	for (let i = 0; i < 160; i += 1) {
		await page.keyboard.press("Tab");
		const active = await page.evaluate(() => {
			const element = document.activeElement;
			if (element === null) {
				return "";
			}
			return (element.getAttribute("aria-label") ?? element.textContent ?? "").trim();
		});
		if (active === name) {
			return;
		}
	}
	throw new Error(`could not reach ${name} with Tab`);
}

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
	await gotoWorkspace(page, `${url}/ui/login`);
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
	if (phone) {
		await tabTo(page, "Menu");
		await page.keyboard.press("Enter");
	}
	await expect(page.locator(".drawer-side ul.menu")).toBeVisible();
	await tabTo(page, "Edit menu");
	await page.keyboard.press("Enter");
	await expect(page.getByRole("button", { name: "Dashboard in the menu" })).toBeFocused();
	for (const title of HIDDEN) {
		await tabTo(page, `${title} in the menu`);
		const saved = page.waitForResponse(
			(response) =>
				response.url().includes("/session/preferences/nav") &&
				response.request().method() === "PUT",
		);
		await page.keyboard.press("Space");
		expect((await saved).ok()).toBe(true);
	}
	if (phone) {
		await page.keyboard.press("Escape");
	} else {
		await tabTo(page, "Done");
		await page.keyboard.press("Enter");
	}
	await expect(page.getByRole("button", { name: "Edit menu" })).toBeFocused();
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
