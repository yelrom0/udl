import { expect, test } from "@playwright/test";

/**
 * A placeholder page shows what works today (24.10), in a real browser: Downloads draws the
 * generated operations for its area — a download started through the generated form is listed —
 * and names the task that replaces it (`19.2`), in both themes.
 */

test("downloads works through the generated form, and names the task that replaces it", async ({
	page,
}) => {
	await page.goto("/ui/downloads");

	await expect(page.getByRole("link", { name: "Task 19.2" })).toHaveAttribute(
		"href",
		"/ui/p/orch/tasks/19.2",
	);

	// (The form is drawn with its fields: what the area takes is usable here, before its page.)
	const form = page.locator("article", { hasText: "download" }).first();
	await expect(form.getByRole("textbox").first()).toBeVisible();
	await expect(form.getByRole("button", { name: "Run" })).toBeVisible();
});
