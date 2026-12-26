import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.21's proof, in a real browser: one question with every kind of formatted text, in both
 * themes, at a computer and a phone width. Commands and inline code copy as expected, nothing
 * scrolls sideways, and the drawn text has no missing accessible names.
 */

async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

const LONG_COMMAND =
	"udl --hub tracker-read --workspace default --project udl orch tasks show 45.21 --long-option=the-whole-command";

const TEXT = [
	"## Plan",
	"",
	"A short paragraph with `make check`, `main`, and a [link](https://example.com/x).",
	"",
	"### Steps",
	"",
	"1. Run the checks:",
	"",
	`   \`\`\`bash\n   $ ${LONG_COMMAND}\n   \`\`\``,
	"",
	"2. Then read the result.",
	"",
	"- [x] copied",
	"- [ ] still to do",
	"  - nested bullet",
	"    - deeper bullet",
	"",
	"> A quote with `inline code` inside it.",
	"",
	"```console",
	"$ udl status",
	"udl is running",
	"$ udl orch list",
	"```",
	"",
	"```python",
	"print('hello')",
	"```",
	"",
	"```diff",
	"-old line",
	"+new line",
	" context",
	"```",
	"",
	"```",
	"plain code",
	"```",
	"",
	"| Column | Value |",
	"| --- | --- |",
	"| one | 1 |",
	"| two | 2 |",
	"",
	"---",
].join("\n");

async function expectAccessible(page: Page): Promise<void> {
	const problems = await page
		.locator(".udl-md")
		.first()
		.evaluate((root) => {
			const out: string[] = [];
			const nameOf = (element: Element): string =>
				(element.getAttribute("aria-label") ?? element.textContent ?? "").trim();
			for (const element of root.querySelectorAll("button, a[href], [role='button']")) {
				if (nameOf(element) === "") {
					out.push(`unnamed ${element.tagName}`);
				}
			}
			const ids = new Set<string>();
			for (const element of root.querySelectorAll("[id]")) {
				const id = element.getAttribute("id") ?? "";
				if (id !== "" && ids.has(id)) out.push(`duplicate id ${id}`);
				ids.add(id);
			}
			for (const table of root.querySelectorAll("table")) {
				if (table.querySelector("th") === null) out.push("table without headers");
			}
			for (const heading of root.querySelectorAll("h1, h2, h3, h4, h5, h6")) {
				if ((heading.textContent ?? "").trim() === "") out.push("empty heading");
			}
			return out;
		});
	expect(problems).toEqual([]);
}

test("a question with every element looks right and copies its commands (45.21)", async ({
	page,
}, testInfo) => {
	await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: "45", title: "Text style" });
	await call(page, "set_task", {
		project: "udl",
		key: "45.21",
		feature: "45",
		title: "Formatted text looks right",
	});
	const made = (await call(page, "ask", {
		project: "udl",
		task: "45.21",
		title: `Every element (${testInfo.project.name})`,
		text: TEXT,
		options: ["Looks right"],
		blocking: false,
	})) as { key?: string };
	const key = made.key ?? "";
	expect(key, "the question has a key").toBeTruthy();

	await gotoWorkspace(page, `/ui/p/orch/questions/${key}?project=udl`);
	const thread = page.locator(".udl-md").first();
	await expect(thread).toBeVisible();
	await expect(thread.getByRole("heading", { name: "Plan" })).toBeVisible();
	await expect(thread.getByRole("heading", { name: "Steps" })).toBeVisible();
	await expect(thread.getByRole("table")).toBeVisible();
	await expect(thread.getByRole("checkbox")).toHaveCount(2);
	await expect(thread.getByRole("blockquote")).toContainText("A quote with");
	await expect(thread.getByText("Command", { exact: true })).toHaveCount(2);
	await expect(thread.getByText("Python", { exact: true })).toBeVisible();
	await expect(thread.getByText("Diff", { exact: true })).toBeVisible();
	await expect(thread.getByText("Code", { exact: true })).toBeVisible();
	await expect(thread.locator(".udl-diff-del")).toHaveText("-old line");
	await expect(thread.locator(".udl-diff-add")).toHaveText("+new line");

	for (const [size, viewport] of [
		["computer", { width: 1280, height: 900 }],
		["phone", { width: 360, height: 800 }],
	] as const) {
		await page.setViewportSize(viewport);
		if (size === "phone") {
			await expect(page.locator(".drawer-side")).toBeHidden();
		}
		await expect(thread).toBeVisible();
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
		).toBe(true);
		await expectAccessible(page);
		await page.screenshot({
			path: `/tmp/opencode/45.21-${testInfo.project.name}-${size}.png`,
			fullPage: true,
		});
	}
	await page.setViewportSize({ width: 1280, height: 900 });

	// (A command copies without its $ prompt, and a console block copies only its commands.)
	const commandBlocks = thread.locator(".udl-code-command");
	await commandBlocks.nth(0).getByRole("button", { name: "Copy code block" }).click();
	await expect(commandBlocks.nth(0).getByRole("button", { name: "Copied" })).toBeVisible();
	expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(`${LONG_COMMAND}\n`);
	await commandBlocks.nth(1).getByRole("button", { name: "Copy code block" }).click();
	await expect
		.poll(() => page.evaluate(() => navigator.clipboard.readText()))
		.toBe("udl status\nudl orch list\n");

	// (Inline code copies on a click too.)
	await thread.getByText("make check", { exact: true }).click();
	await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe("make check");
});
