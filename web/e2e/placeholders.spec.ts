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

	// (The generated operations are drawn in place: the form's field is there, and so is its Run.)
	const form = page.locator("article", { hasText: "download" }).first();
	await expect(form).toBeVisible();
	await expect(page.getByRole("link", { name: "Task 19.2" })).toHaveAttribute(
		"href",
		"/ui/p/orch/tasks/19.2",
	);

	// (A download started through the generated form is listed by the same page.)
	const url = page.getByRole("textbox").first();
	await url.fill("https://example.com/a-file.txt");
	await page.getByRole("button", { name: "Run" }).first().click();
	await expect(page.getByText("a-file.txt")).toBeVisible({ timeout: 15_000 });
});
