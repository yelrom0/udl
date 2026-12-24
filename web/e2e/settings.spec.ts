import { expect, type Page, test } from "@playwright/test";

/**
 * 45.7: all settings pages live under Settings, with a second list beside them (above on a phone).
 * The pages are reached by keyboard alone, at a wide width and on a phone, in both themes (the
 * config's two projects).
 */

async function tabTo(page: Page, name: string): Promise<void> {
	for (let i = 0; i < 120; i += 1) {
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

const PAGES = [
	{ link: "Accounts", heading: "Accounts" },
	{ link: "Plugins", heading: "Plugins" },
	{ link: "Databases", heading: "Databases" },
	{ link: "General", heading: "Settings" },
];

async function goThroughSettingsByKeyboard(page: Page): Promise<void> {
	for (const { link, heading } of PAGES) {
		await tabTo(page, link);
		await page.keyboard.press("Enter");
		await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
		const settings = page.getByRole("navigation", { name: "Settings" });
		await expect(settings.getByRole("link", { name: link })).toHaveClass(/menu-active/);
	}
}

test("Settings gathers every settings page, reachable by keyboard, wide and on a phone", async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto("/ui/");
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();

	await tabTo(page, "Settings");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/\/ui\/accounts\/?$/);
	await expect(page.getByRole("heading", { level: 1, name: "Accounts" })).toBeVisible();

	// (At a wide width the Settings list is beside the page.)
	const wideSettings = page.getByRole("navigation", { name: "Settings" });
	await expect(wideSettings).toBeVisible();
	const wideNav = await wideSettings.boundingBox();
	const wideMain = await page.getByRole("main").boundingBox();
	expect(wideNav).not.toBeNull();
	expect(wideMain).not.toBeNull();
	if (wideNav !== null && wideMain !== null) {
		expect(wideNav.x + wideNav.width).toBeLessThanOrEqual(wideMain.x + 2);
	}
	await goThroughSettingsByKeyboard(page);

	await page.setViewportSize({ width: 390, height: 844 });
	await page.goto("/ui/");
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	await tabTo(page, "Menu");
	await page.keyboard.press("Enter");
	await tabTo(page, "Settings");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/\/ui\/accounts\/?$/);
	await expect(page.getByRole("heading", { level: 1, name: "Accounts" })).toBeVisible();

	// (On a phone the Settings list is above the page.)
	const phoneSettings = page.getByRole("navigation", { name: "Settings" });
	await expect(phoneSettings).toBeVisible();
	const phoneNav = await phoneSettings.boundingBox();
	const phoneMain = await page.getByRole("main").boundingBox();
	expect(phoneNav).not.toBeNull();
	expect(phoneMain).not.toBeNull();
	if (phoneNav !== null && phoneMain !== null) {
		expect(phoneNav.y + phoneNav.height).toBeLessThanOrEqual(phoneMain.y + 2);
	}
	await goThroughSettingsByKeyboard(page);
});

test("an old settings address opens inside Settings", async ({ page }) => {
	await page.goto("/ui/plugins");
	await expect(page.getByRole("heading", { level: 1, name: "Plugins" })).toBeVisible();

	const settings = page.getByRole("navigation", { name: "Settings" });
	await expect(settings).toBeVisible();
	await expect(settings.getByRole("link", { name: "Plugins" })).toHaveClass(/menu-active/);
	await expect(page.getByRole("link", { name: "Settings", exact: true }).first()).toHaveClass(
		/menu-active/,
	);
});
