import { expect, type Page, test } from "@playwright/test";
import { SIGNED_IN } from "./helpers";

/**
 * 45.1's proof, in a real browser: the board by state draws a column per state, and a task
 * moves from To do to In progress by drag and by the card's Move to… menu — the same udl call,
 * read back by the page. Playwright runs every test in both the light and dark projects.
 */

test.use({ storageState: SIGNED_IN });

/** The board's own element, by its accessible name, in its shadow root. */
function named(page: Page, name: string) {
	return page.locator(`.udl-plugin-slot [aria-label="${name}"]`).first();
}

/** One of the plugin's operations, through the API, the way the page calls it. */
async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

interface Seeded {
	readonly task: string;
	readonly title: string;
}

/** A project, a feature and one open task of this run's own. */
async function seed(page: Page, run: string, title: string): Promise<Seeded> {
	await page.goto("/ui/");
	const feature = `state-${run}`;
	const task = `${feature}.1`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "States" });
	await call(page, "set_task", { project: "udl", key: task, feature, title });
	return { task, title };
}

test("a task dragged to In progress lands in that column (45.1)", async ({ page }, testInfo) => {
	const { task, title } = await seed(page, `${testInfo.project.name}-drag`, "Dragged task");

	await page.goto("/ui/p/orch/board?view=states");

	// (The six columns are there, and the task starts in To do.)
	for (const name of ["To do", "In progress", "Blocked", "Ready", "Merged", "Done"]) {
		await expect(named(page, name)).toBeVisible();
	}
	await expect(named(page, "To do").locator(`[data-task="${task}"]`)).toBeVisible();

	// (Drag it onto In progress: the column takes what is carried.)
	await named(page, `${task} ${title}`).dispatchEvent("dragstart");
	await named(page, "In progress").dispatchEvent("drop");

	await expect(named(page, "In progress").locator(`[data-task="${task}"]`)).toBeVisible({
		timeout: 15_000,
	});
	await expect(named(page, "To do").locator(`[data-task="${task}"]`)).toHaveCount(0);
});

test("a task moves to In progress from its Move to… menu (45.1)", async ({ page }, testInfo) => {
	const { task, title } = await seed(page, `${testInfo.project.name}-menu`, "Menu task");

	await page.goto("/ui/p/orch/board?view=states");
	const card = named(page, `${task} ${title}`);
	await expect(card).toBeVisible();

	await card.getByRole("button", { name: "Move to…" }).click();
	await card.getByRole("menuitem", { name: "In progress" }).click();

	await expect(named(page, "In progress").locator(`[data-task="${task}"]`)).toBeVisible({
		timeout: 15_000,
	});
});
