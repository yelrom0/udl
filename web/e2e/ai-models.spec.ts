import { expect, type Page, type TestInfo, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 20.12: the AI page's models lead to a model's own page (its name with two slashes), its
 * activity links to its task, and the arrow goes back to the model. Both themes run as projects;
 * the phone width is checked too.
 */

test.use({ storageState: SIGNED_IN });

/** What a test opened: its tasks, cancelled after each test, also after a failure. */
const openedByPage = new WeakMap<Page, string[]>();
function opened(page: Page): string[] {
	let found = openedByPage.get(page);
	if (found === undefined) {
		found = [];
		openedByPage.set(page, found);
	}
	return found;
}

test.afterEach(async ({ page }) => {
	const mine = openedByPage.get(page);
	if (mine === undefined) {
		return;
	}
	openedByPage.delete(page);
	const headers = { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin };
	for (const key of mine) {
		try {
			await page.request.post("/plugins/orch/move_task", {
				data: { project: "udl", key, to: "cancelled" },
				headers,
			});
		} catch {
			// (A page gone after a failure leaves nothing to cancel through it.)
		}
	}
});

async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

async function seed(page: Page, run: string): Promise<string> {
	await gotoWorkspace(page, "/ui/");
	const feature = `e2e-ai-${run}`;
	const task = `${feature}.1`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Models" });
	await call(page, "set_task", {
		project: "udl",
		key: task,
		feature,
		title: "A task the model worked on",
	});
	opened(page).push(task);
	return task;
}

test("AI → a model with two slashes → its task → back by the arrow", async ({
	page,
}, testInfo: TestInfo) => {
	const task = await seed(page, testInfo.project.name);
	const model = "ernie/free";
	await page.route("**/ai/models", async (route) => {
		if (route.request().method() === "GET") {
			await route.fulfill({
				json: { models: [{ provider: "openrouter", name: model }], problems: [] },
			});
			return;
		}
		await route.continue();
	});
	await page.route("**/plugins/orch/models_in_use", async (route) => {
		await route.fulfill({
			json: {
				models: [
					{
						provider: "openrouter",
						name: model,
						running: 1,
						last_used: "2026-12-26T10:00:00Z",
					},
				],
			},
		});
	});
	await page.route("**/plugins/orch/model_activity", async (route) => {
		await route.fulfill({
			json: {
				now: [],
				recent: [
					{
						kind: "task",
						title: "A task the model worked on",
						project: "udl",
						key: task,
						agent: "",
						state: "done",
						start: "2026-12-26T09:50:00Z",
						end: "2026-12-26T10:00:00Z",
						turns: 2,
						tokens: 120,
						cost: 0.1,
					},
				],
				total: 1,
			},
		});
	});

	await gotoWorkspace(page, "/ui/ai");
	const inUse = page.locator(".udl-plugin-slot").getByRole("link", { name: model });
	await expect(inUse).toBeVisible();
	await inUse.click();
	await expect(page).toHaveURL(/\/ai\/models\/openrouter\/ernie\/free/);
	await expect(page.getByRole("heading", { level: 1, name: model })).toBeVisible();
	await expect(page.getByText("A task the model worked on")).toBeVisible();
	await page.getByRole("link", { name: "A task the model worked on" }).click();
	await expect(page).toHaveURL(/\/p\/orch\/tasks\//);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav).toBeVisible();
	await nav.getByRole("link", { name: /^←/ }).click();
	await expect(page).toHaveURL(/\/ai\/models\/openrouter\/ernie\/free/);
	await expect(page.getByRole("heading", { level: 1, name: model })).toBeVisible();

	// (A phone's width: the model's page fits, with no sideways scroll.)
	await page.setViewportSize({ width: 360, height: 800 });
	await gotoWorkspace(page, "/ui/ai/models/openrouter/ernie/free");
	await expect(page.getByRole("heading", { level: 1, name: model })).toBeVisible();
	expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
		true,
	);
});
