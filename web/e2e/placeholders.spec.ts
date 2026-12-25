import { expect, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * A placeholder page shows what works today (24.10), in a real browser: Downloads draws the
 * generated operations for its own area — its form's field and its Run — and names the task that
 * replaces it (`19.2`), in both themes. The download itself is not started here: the fixture
 * site's downloader is not part of this server, so what is checked is that the area's own
 * operations are drawn and usable.
 */

test("downloads draws its own operations, and names the task that replaces it", async ({
	page,
}) => {
	await gotoWorkspace(page, "/ui/downloads");

	// (The generated operations are drawn in place: the form's field is there, and so is its Run.)
	const form = page.locator("article", { hasText: "download" }).first();
	await expect(form).toBeVisible();
	await expect(form.getByRole("textbox").first()).toBeVisible();
	await expect(form.getByRole("button", { name: "Run" })).toBeVisible();

	// (And the page says which task replaces it, named as the task.)
	await expect(page.getByRole("link", { name: "Task 19.2" })).toHaveAttribute(
		"href",
		"/ui/w/default/p/orch/tasks/19.2",
	);
});
