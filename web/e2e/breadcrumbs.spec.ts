import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 45.14: breadcrumbs on the shell's own pages and the orchestrator's, the way back when the page
 * before is not on the trail, and one line on a phone (the middle crumbs shorten to `…`).
 */

test.use({ storageState: SIGNED_IN });

async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

async function seed(page: Page, run: string): Promise<void> {
	await gotoWorkspace(page, "/ui/");
	const feature = `e2e-bc-${run}`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Breadcrumbs" });
	await call(page, "set_task", {
		project: "udl",
		key: `${feature}.1`,
		feature,
		title: "A thing worth doing",
	});
}

test("a filtered board's project crumb goes back to what it was filtered to", async ({
	page,
}, testInfo) => {
	await seed(page, testInfo.project.name);
	await gotoWorkspace(page, "/ui/p/orch/board?project=udl&text=thing");
	await expect(page.locator(".udl-plugin-slot").getByText("A thing worth doing")).toBeVisible();
	await page.locator('.udl-plugin-slot a[href*="/tasks/"]').first().click();
	await expect(page).toHaveURL(/\/p\/orch\/tasks\//);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav).toBeVisible();
	await nav.getByRole("link", { name: "udl" }).click();
	await expect(page).toHaveURL(/\/p\/orch\/board/);
	await expect(page).toHaveURL(/text=thing/);
	await expect(page.locator('.udl-plugin-slot input[aria-label="Text"]')).toHaveValue("thing");
});

test("Settings → Accounts → the Settings crumb goes back to Settings", async ({ page }) => {
	await gotoWorkspace(page, "/ui/settings");
	await page.getByRole("navigation", { name: "Settings" }).getByRole("link", { name: "Accounts" }).click();
	await expect(page).toHaveURL(/\/accounts/);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav.getByRole("link", { name: "Settings" })).toBeVisible();
	await expect(nav.getByText("Accounts")).toBeVisible();
	await nav.getByRole("link", { name: "Settings" }).click();
	await expect(page).toHaveURL(/\/settings/);
	await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
});

test("the trail stays on one line on a phone", async ({ page }, testInfo) => {
	await seed(page, `${testInfo.project.name}-phone`);
	await page.setViewportSize({ width: 360, height: 780 });
	await gotoWorkspace(page, "/ui/p/orch/board?project=udl&text=thing");
	await page.locator('.udl-plugin-slot a[href*="/tasks/"]').first().click();
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav).toBeVisible();
	const box = await nav.boundingBox();
	expect(box).not.toBeNull();
	if (box !== null) {
		expect(box.x).toBeGreaterThanOrEqual(0);
		expect(box.x + box.width).toBeLessThanOrEqual(361);
		expect(box.height).toBeLessThan(80);
	}
});
