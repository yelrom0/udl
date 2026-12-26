import { expect, type Page, test } from "@playwright/test";
import {
	acceptPasswordInvite,
	gotoWorkspace,
	hub,
	SIGNED_IN,
	seedProject,
	unique,
} from "./helpers";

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
	["AI model", "/ui/ai/models/-/deepseek/deepseek-v4.1"],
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

/** The requests a page made that answered with an error. */
function failures(page: Page): string[] {
	const failed: string[] = [];
	page.on("response", (response) => {
		if (response.status() >= 400) {
			failed.push(`${response.request().method()} ${response.url()} → ${response.status()}`);
		}
	});
	return failed;
}

test("the AI page and a model's page open for a person who may not read orch", async ({ page }) => {
	const { url } = hub();
	const handle = unique("aiguest");
	await seedProject(page, url, "default", "alpha", "a1", "Alpha screens", "Alpha work", handle);
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Gina",
		role: "guest",
	});
	const failed = failures(page);
	for (const path of ["/ui/ai/", "/ui/ai/models/-/deepseek/deepseek-v4.1"]) {
		await gotoWorkspace(page, `${url}${path}`);
		await page.waitForLoadState("networkidle");
		await expect(page.getByRole("alert")).toHaveCount(0);
	}
	expect(failed).toEqual([]);
});

test("the AI page and a model's page open with orch switched off", async ({ page }) => {
	await page.route("**/ui/plugins.json", async (route) => {
		const answer = await route.fetch();
		const body = (await answer.json()) as { plugins?: { name?: string }[]; problems?: unknown[] };
		await route.fulfill({
			json: {
				plugins: (body.plugins ?? []).filter((one) => one.name !== "orch"),
				problems: body.problems ?? [],
			},
		});
	});
	const failed = failures(page);
	for (const path of ["/ui/ai/", "/ui/ai/models/-/deepseek/deepseek-v4.1"]) {
		await gotoWorkspace(page, path);
		await page.waitForLoadState("networkidle");
		await expect(page.getByRole("alert")).toHaveCount(0);
	}
	expect(failed).toEqual([]);
});
