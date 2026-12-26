import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 29.15's proof, in a real browser: a task tagged `bug` shows its chip, the header's search box
 * finds it by a word of its title and by `tag:bug`, the results are links, and a chip goes to
 * the same search. The server runs the real plugin on a SQLite database, so what the page shows
 * is what `orch_search` answers.
 */

test.use({ storageState: SIGNED_IN });

/** One of the plugin's elements, by its accessible name, in its shadow root. */
function named(page: Page, name: string) {
	return page.locator(`.udl-plugin-slot [aria-label="${name}"]`).first();
}

/** One of the plugin's operations, through the API, the way a page calls it. */
async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

/** Two tasks tagged `bug` and one that is not, in a feature of this run's own. */
async function seed(page: Page, run: string): Promise<{ first: string; second: string }> {
	await gotoWorkspace(page, "/ui/");
	const feature = `e2e-${run}`;
	const first = `${feature}.1`;
	const second = `${feature}.2`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Searching" });
	await call(page, "set_task", {
		project: "udl",
		key: first,
		feature,
		title: "The importer's numbers",
		tags: ["bug"],
	});
	await call(page, "set_task", {
		project: "udl",
		key: second,
		feature,
		title: "A second bug",
		tags: ["bug"],
	});
	await call(page, "set_task", {
		project: "udl",
		key: `${feature}.3`,
		feature,
		title: "Nothing wrong here",
	});
	return { first, second };
}

test("a search finds a task by a word and by its tag, and a chip goes to it (29.15)", async ({
	page,
}, testInfo) => {
	const { first, second } = await seed(page, testInfo.project.name);

	// (The task's own page: its tags are chips, each a link to the search for it.)
	await gotoWorkspace(page, `/ui/p/orch/tasks/${first}`);
	const chip = named(page, "Tags").getByRole("link", { name: "bug" });
	await expect(chip).toHaveAttribute("href", "/ui/w/default/p/orch/search?q=tag%3Abug");

	// (The header's box, on every page: a word of a title.)
	await gotoWorkspace(page, "/ui/p/orch/board");
	const box = named(page, "Find a task, or tag:bug");
	await box.fill("importer");
	await box.press("Enter");

	await expect(page).toHaveURL(/\/ui\/w\/default\/p\/orch\/search\?q=importer/);
	await expect(
		named(page, "Results").getByRole("link", { name: new RegExp(`^${first.replace(".", "\\.")}`) }),
	).toBeVisible();
	await expect(
		named(page, "Results").getByRole("link", {
			name: new RegExp(`^${second.replace(".", "\\.")}`),
		}),
	).toHaveCount(0);

	// (The chip's own link: the same search.)
	await gotoWorkspace(page, `/ui/p/orch/tasks/${first}`);
	await named(page, "Tags").getByRole("link", { name: "bug" }).click();

	await expect(page).toHaveURL(/\/ui\/w\/default\/p\/orch\/search\?q=tag%3Abug/);
	const results = named(page, "Results");
	await expect(
		results.getByRole("link", { name: new RegExp(`^${first.replace(".", "\\.")}`) }),
	).toBeVisible();
	await expect(
		results.getByRole("link", { name: new RegExp(`^${second.replace(".", "\\.")}`) }),
	).toBeVisible();
	await expect(results.getByText("Nothing wrong here")).toHaveCount(0);
});

test("a numeric task key is found as written, after reload, Back and Forward (29.18)", async ({
	page,
}, testInfo) => {
	await seed(page, testInfo.project.name);
	await call(page, "set_feature", { project: "udl", key: "1", title: "Numbers" });
	await call(page, "set_task", { project: "udl", key: "1.1", feature: "1", title: "First" });
	await call(page, "set_task", { project: "udl", key: "1.10", feature: "1", title: "Tenth" });

	await gotoWorkspace(page, "/ui/p/orch/board");
	const box = named(page, "Find a task, or tag:bug");
	await box.fill("1.1");
	await box.press("Enter");
	await expect(page).toHaveURL(/\/ui\/w\/default\/p\/orch\/search\?q=1\.1$/);
	const results = named(page, "Results");
	await expect(results.getByRole("link", { name: "1.1 First" })).toBeVisible();

	await box.fill("1.10");
	await box.press("Enter");
	await expect(page).toHaveURL(/\/ui\/w\/default\/p\/orch\/search\?q=1\.10$/);
	await expect(results.getByRole("link", { name: "1.10 Tenth" })).toBeVisible();
	await expect(results.getByRole("link", { name: "1.1 First" })).toHaveCount(0);

	await page.reload();
	await expect(results.getByRole("link", { name: "1.10 Tenth" })).toBeVisible();
	await expect(results.getByRole("link", { name: "1.1 First" })).toHaveCount(0);

	await page.goBack();
	await expect(page).toHaveURL(/\/ui\/w\/default\/p\/orch\/search\?q=1\.1$/);
	await expect(results.getByRole("link", { name: "1.1 First" })).toBeVisible();

	await page.goForward();
	await expect(page).toHaveURL(/\/ui\/w\/default\/p\/orch\/search\?q=1\.10$/);
	await expect(results.getByRole("link", { name: "1.10 Tenth" })).toBeVisible();
	await expect(results.getByRole("link", { name: "1.1 First" })).toHaveCount(0);
});
