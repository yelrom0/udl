import { expect, type Page, type TestInfo, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 29.4's proof, in a real browser: the board draws a project's features, its agents and what is
 * suggested, and a suggestion dragged onto an agent's column is assigned to it — udl's own
 * answer, read back by the page.
 *
 * The e2e server runs the real orchestrator plugin on a SQLite database with automations off
 * (no dispatcher), so what a drop does here is what `orch_assign` does: the task lands on that
 * agent's queue, `queued`, and the board is read again to show it. The dispatcher is what moves
 * it on to `in_progress`, and it is not running in this harness.
 */

test.use({ storageState: SIGNED_IN });

/** This run's name: the project's, plus the repeat and retry when they are not the first. */
function run(testInfo: TestInfo): string {
	const parts = [testInfo.project.name];
	if (testInfo.repeatEachIndex !== 0) parts.push(String(testInfo.repeatEachIndex));
	if (testInfo.retry !== 0) parts.push(String(testInfo.retry));
	return parts.join("-");
}

/** The project the unsized-feature test makes for its own run. */
function boardProject(testInfo: TestInfo): string {
	return `board-${run(testInfo)}`;
}

test.afterEach(async ({ page }, testInfo) => {
	try {
		await call(page, "delete_project", { name: boardProject(testInfo) });
	} catch {
		// (The page may already be gone when a test failed before seeding.)
	}
});

/** The board's own element, by its accessible name (`section[aria-label]`), in its shadow root. */
function named(page: Page, name: string) {
	return page.locator(`.udl-plugin-slot [aria-label="${name}"]`).first();
}

/** One of the plugin's operations, through the API, the way the page calls it. */
async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		// (A write with a session's cookie says where it comes from, as a browser's own does.)
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

/** What this run seeded: its own feature, agent and task, so the light and dark runs — one
 * server, one database — do not find each other's already assigned. */
interface Seeded {
	readonly agent: string;
	readonly task: string;
}

/** A project, a feature, an agent and one task nothing waits on: enough for a suggestion. */
async function seed(page: Page, run: string): Promise<Seeded & { readonly title: string }> {
	// (A page first: a write says where it comes from, and that is the server's own address.)
	await gotoWorkspace(page, "/ui/");
	const feature = `e2e-board-${run}`;
	const agent = `fake-board-${run}`;
	const task = `${feature}.1`;
	const title = `A thing worth doing ${run}`;
	// (The one project the e2e server's other specs seed too: a second one would make "the only
	// project" ambiguous for every operation that leaves it out.)
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Screens" });
	await call(page, "set_agent", {
		name: agent,
		title: "Fake",
		runner: "claude-code",
		role: "implementer",
		projects: ["udl"],
	});
	await call(page, "set_task", {
		project: "udl",
		key: task,
		feature,
		title,
	});
	return { agent, task, title };
}

test("a suggestion dragged onto an agent is assigned to it (29.4)", async ({ page }, testInfo) => {
	const { agent, task, title } = await seed(page, run(testInfo));

	// (The text filter keeps this run's suggestion alone: other specs' tasks are in the same
	// project, and the board shows only its ten best suggestions.)
	await gotoWorkspace(page, `/ui/p/orch/board?text=${encodeURIComponent(title)}`);

	// (Its three panes: the feature with its bar, the agent's column, and what is suggested.)
	await expect(named(page, "Features")).toBeVisible();
	await expect(named(page, agent)).toBeVisible();
	await expect(named(page, "Suggested")).toBeVisible();
	await expect(named(page, "Suggested").getByText(title)).toBeVisible();

	// (A drag carries the suggestion; the column is what takes it.)
	await named(page, `Suggested: ${task} ${title}`).dispatchEvent("dragstart");
	await named(page, agent).dispatchEvent("drop");

	// (The board is read again, and the queue it draws is udl's: the task is the agent's now.)
	await expect(named(page, agent).locator(`[data-task="${task}"]`)).toBeVisible({
		timeout: 15_000,
	});
	await expect(named(page, `${task} ${title}`)).toContainText("queued");
});

test("a feature whose tasks have no sizes counts its tasks, not 0 of 0 points (45.19)", async ({
	page,
}, testInfo) => {
	const project = boardProject(testInfo);
	const feature = `unsized-${run(testInfo)}`;
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: project, title: project });
	await call(page, "set_feature", { project, key: feature, title: "Unsized things" });
	await call(page, "set_task", {
		project,
		key: `${feature}.1`,
		feature,
		title: "First unsized",
	});
	await call(page, "set_task", {
		project,
		key: `${feature}.2`,
		feature,
		title: "Second unsized",
	});

	await gotoWorkspace(page, `/ui/p/orch/board?project=${project}`);
	const block = named(page, `${feature} · Unsized things`);
	await expect(block).toBeVisible();
	await expect(block).toContainText("0 of 2 tasks");
	await expect(block).not.toContainText("0 of 0 points");
});

test("the board's filters are in the URL, and the page is given them (29.4)", async ({
	page,
}, testInfo) => {
	await seed(page, run(testInfo));

	await gotoWorkspace(page, "/ui/p/orch/board?text=nothing-like-this");
	// (The text filter is the query's: the page draws nothing that matches it, and says so.)
	await expect(page.locator(".udl-plugin-slot").getByText("Nothing matches that.")).toBeVisible();
	// (And the box shows what the URL said, so the page is the one someone was sent.)
	await expect(page.locator('.udl-plugin-slot input[aria-label="Text"]')).toHaveValue(
		"nothing-like-this",
	);
});
