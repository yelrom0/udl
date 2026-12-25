import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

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

async function goThroughSettingsByKeyboard(
	page: Page,
	phone: boolean,
	pages: readonly { link: string; heading: string }[] = PAGES,
): Promise<void> {
	let current = "Accounts";
	for (const { link, heading } of pages) {
		if (phone) {
			await tabTo(page, `Settings: ${current}`);
			await page.keyboard.press("Enter");
			const details = page.locator("details");
			await expect(details).toHaveJSProperty("open", true);
			await tabTo(page, link);
			await page.keyboard.press("Enter");
		} else {
			await tabTo(page, link);
			await page.keyboard.press("Enter");
		}
		await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
		if (phone) {
			// (On the next page the phone's list starts closed again, saying where one is.)
			await expect(page.locator("details")).toHaveJSProperty("open", false);
			await expect(page.locator("details summary")).toHaveText(`Settings: ${link}`);
			current = link;
		} else {
			const settings = page.getByRole("navigation", { name: "Settings" });
			await expect(settings.getByRole("link", { name: link })).toHaveClass(/menu-active/);
		}
	}
}

test("Settings gathers every settings page, reachable by keyboard, wide and on a phone", async ({
	page,
}) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await gotoWorkspace(page, "/ui/");
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();

	await tabTo(page, "Settings");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/\/ui\/w\/default\/accounts\/?$/);
	await expect(page.getByRole("heading", { level: 1, name: "Accounts" })).toBeVisible();

	// (At a wide width the Settings list is beside the page, not a closed phone list.)
	const wideSettings = page.getByRole("navigation", { name: "Settings" });
	await expect(wideSettings).toBeVisible();
	await expect(page.locator("details")).toBeHidden();
	const wideNav = await wideSettings.boundingBox();
	const wideMain = await page.getByRole("main").boundingBox();
	expect(wideNav).not.toBeNull();
	expect(wideMain).not.toBeNull();
	if (wideNav !== null && wideMain !== null) {
		expect(wideNav.x + wideNav.width).toBeLessThanOrEqual(wideMain.x + 2);
	}
	await goThroughSettingsByKeyboard(page, false);

	await page.setViewportSize({ width: 390, height: 844 });
	await gotoWorkspace(page, "/ui/");
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	await tabTo(page, "Menu");
	await page.keyboard.press("Enter");
	await tabTo(page, "Settings");
	await page.keyboard.press("Enter");
	await expect(page).toHaveURL(/\/ui\/w\/default\/accounts\/?$/);
	const phoneHeading = page.getByRole("heading", { level: 1, name: "Accounts" });
	await expect(phoneHeading).toBeVisible();

	// (On a phone the page's heading starts in the first 844 px: the list is closed above it.)
	const headingBox = await phoneHeading.boundingBox();
	expect(headingBox).not.toBeNull();
	if (headingBox !== null) {
		expect(headingBox.y + headingBox.height).toBeLessThanOrEqual(844);
	}
	const phoneDetails = page.locator("details");
	await expect(phoneDetails).toBeVisible();
	await expect(phoneDetails).toHaveJSProperty("open", false);
	await expect(phoneDetails.locator("summary")).toHaveText("Settings: Accounts");
	const phoneSettings = page.getByRole("navigation", { name: "Settings" });
	await expect(phoneSettings).toBeVisible();
	await expect(phoneSettings.locator("a").first()).toBeHidden();
	// (Accounts was reached from the main menu; the other pages are reached through the summary.)
	await goThroughSettingsByKeyboard(page, true, PAGES.slice(1));
});

test("the audit log settings choose, say what stops, save, and fit a phone", async ({ page }) => {
	await page.setViewportSize({ width: 1440, height: 900 });
	await page.goto("/ui/settings");
	const section = page.locator("#audit-log");
	await expect(section.getByRole("heading", { name: "Audit log" })).toBeVisible();
	const reads = section.getByLabel(/Reads by a person/);
	await expect(reads).not.toBeChecked();
	await reads.check();
	await expect(section.getByText("Nothing will stop being recorded.")).toBeVisible();
	await section.getByLabel(/Changes by a person/).uncheck();
	await expect(
		section.getByText(/Will no longer be recorded: Changes by a person/),
	).toBeVisible();
	await section.getByRole("button", { name: "Save" }).click();
	await expect(section.getByLabel(/Changes by a person/)).not.toBeChecked();
	await page.reload();
	await expect(page.locator("#audit-log").getByLabel(/Reads by a person/)).toBeChecked();
	// (Put the choices back.)
	await page
		.locator("#audit-log")
		.getByLabel(/Reads by a person/)
		.uncheck();
	await page
		.locator("#audit-log")
		.getByLabel(/Changes by a person/)
		.check();
	await page.locator("#audit-log").getByRole("button", { name: "Save" }).click();
	await expect(page.locator("#audit-log").getByLabel(/Changes by a person/)).toBeChecked();

	await page.setViewportSize({ width: 390, height: 844 });
	await page.reload();
	const box = await page.locator("#audit-log").boundingBox();
	expect(box).not.toBeNull();
	if (box !== null) {
		expect(box.x + box.width).toBeLessThanOrEqual(390);
	}
	await expect(page.locator("#audit-log").getByRole("button", { name: "Save" })).toBeVisible();
});

test("an old settings address opens inside Settings", async ({ page }) => {
	await gotoWorkspace(page, "/ui/plugins");
	await expect(page.getByRole("heading", { level: 1, name: "Plugins" })).toBeVisible();

	const settings = page.getByRole("navigation", { name: "Settings" });
	await expect(settings).toBeVisible();
	await expect(settings.getByRole("link", { name: "Plugins" })).toHaveClass(/menu-active/);
	await expect(page.getByRole("link", { name: "Settings", exact: true }).first()).toHaveClass(
		/menu-active/,
	);
});
