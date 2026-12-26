import { expect, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

// 45.18: no page of the menu that draws operations opens with an error, and every request it
// makes answers below 400.
test.use({ storageState: SIGNED_IN });

const PAGES = [
	["Subscriptions", "/ui/subscriptions/"],
	["Actions", "/ui/actions/"],
	["Events", "/ui/events/"],
	["Runs", "/ui/runs/"],
	["Schedules", "/ui/schedules/"],
	["Chains", "/ui/chains/"],
	["Sites", "/ui/sites/"],
	["Accounts", "/ui/accounts/"],
	["Databases", "/ui/databases/"],
	["Downloads", "/ui/downloads/"],
	["AI", "/ui/ai/"],
	["Settings", "/ui/settings"],
] as const;

for (const [name, path] of PAGES) {
	test(`${name} opens with no error`, async ({ page }) => {
		const failed: string[] = [];
		page.on("response", (response) => {
			if (response.status() >= 400) {
				failed.push(`${response.request().method()} ${response.url()} → ${response.status()}`);
			}
		});
		await gotoWorkspace(page, path);
		await page.waitForLoadState("networkidle");
		await expect(page.getByRole("alert")).toHaveCount(0);
		expect(failed).toEqual([]);
	});
}
