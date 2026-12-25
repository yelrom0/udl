import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 29.14's proof, in a real browser: a feature's page starts with its contents — a link to each
 * of its sections by anchor, a spec's own headings under the spec — and its sections fold, the
 * fold kept for the reader who made it: reload and Comments is still folded, in both themes.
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

/** A feature with a spec whose headings the contents list, two tasks and a note. */
async function seed(page: Page, run: string): Promise<string> {
	await gotoWorkspace(page, "/ui/");
	// (Its own key, so a spec that seeds `e2e-<theme>` finds its own feature and not this one.)
	const feature = `contents-${run}`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", {
		project: "udl",
		key: feature,
		title: "Screens",
		spec: "## What it is\n\n### What it does\n\nThe screens.",
	});
	await call(page, "set_task", {
		project: "udl",
		feature,
		key: `${feature}.1`,
		title: "The first thing",
	});
	await call(page, "add_note", {
		project: "udl",
		owner_kind: "feature",
		owner: feature,
		note_kind: "decision",
		text: "The feature's own note.",
	});
	return feature;
}

test("a page's contents jump to its sections, and a fold is kept (29.14)", async ({
	page,
}, testInfo) => {
	const feature = await seed(page, testInfo.project.name);
	await gotoWorkspace(page, `/ui/p/orch/features/${feature}`);

	// (Its contents, under the breadcrumb: each section, and the spec's ### under the spec.)
	const contents = page.locator('.udl-plugin-slot nav[aria-label="Contents"]').first();
	await expect(contents).toBeVisible();
	await expect(contents.getByRole("link", { name: "Spec" })).toHaveAttribute("href", "#spec");
	await expect(contents.getByRole("link", { name: "What it does" })).toHaveAttribute(
		"href",
		"#spec-what-it-does",
	);
	// (The drawn spec anchors that heading, so the link has somewhere to go.)
	await expect(named(page, "Spec").getByRole("heading", { name: "What it does" })).toHaveAttribute(
		"id",
		"spec-what-it-does",
	);

	// (Following the contents to Tasks lands on the tasks, which are there.)
	await contents.getByRole("link", { name: "Tasks" }).click();
	await expect(named(page, "Tasks").getByRole("link", { name: `${feature}.1` })).toBeVisible();

	// (Comments folds from its own header, and stays folded across a reload — for this reader.)
	const notes = named(page, "Comments");
	const header = notes.getByRole("button", { name: "Comments" });
	await expect(header).toHaveAttribute("aria-expanded", "true");
	await header.click();
	await expect(header).toHaveAttribute("aria-expanded", "false");
	await page.reload();
	await expect
		.poll(
			async () =>
				page
					.locator('.udl-plugin-slot [aria-label="Comments"] button')
					.first()
					.getAttribute("aria-expanded"),
			{ timeout: 15_000 },
		)
		.toBe("false");

	// (And the contents link to it unfolds it again: following a link is asking to see it.)
	await page
		.locator('.udl-plugin-slot nav[aria-label="Contents"]')
		.first()
		.getByRole("link", { name: "Comments" })
		.click();
	await expect(named(page, "Comments").getByRole("button", { name: "Comments" })).toHaveAttribute(
		"aria-expanded",
		"true",
	);
	await expect(named(page, "Comments").getByText("The feature's own note.")).toBeVisible();
});
