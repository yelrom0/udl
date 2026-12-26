import { mkdirSync } from "node:fs";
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
	// (The question's own text is at the top once, not again as the thread's first message.)
	await expect(page.locator(".udl-md h2", { hasText: "Plan" })).toHaveCount(1);
	// (A command wraps inside its block instead of running out of sight; other code scrolls and
	// can be reached and scrolled by keyboard.)
	const commandPre = thread.locator(".udl-code-command .udl-code-pre").first();
	expect(
		await commandPre.evaluate((element) => {
			const style = getComputedStyle(element);
			return {
				whiteSpace: style.whiteSpace,
				overflowWrap: style.overflowWrap,
				scrolls: element.scrollWidth > element.clientWidth + 1,
			};
		}),
	).toEqual({ whiteSpace: "pre-wrap", overflowWrap: "anywhere", scrolls: false });
	const plainPre = thread.locator(".udl-code:not(.udl-code-command) .udl-code-pre").first();
	expect(await plainPre.getAttribute("tabindex")).toBe("0");
	// (A checkbox list item has no bullet beside it.)
	const checkboxItem = thread.locator("li:has(> input[type='checkbox'])").first();
	expect(await checkboxItem.evaluate((element) => getComputedStyle(element).listStyleType)).toBe(
		"none",
	);
	// (Links have at least 4.5:1 contrast in either theme.)
	const contrast = await thread
		.locator("a[href]")
		.first()
		.evaluate((link) => {
			const linear = (value: string): [number, number, number] => {
				const oklch = /oklch\(([\d.-]+) ([\d.-]+) ([\d.-]+)/.exec(value);
				const oklab = /oklab\(([\d.-]+) ([\d.-]+) ([\d.-]+)/.exec(value);
				if (oklch !== null || oklab !== null) {
					const [L, a, b] =
						oklch !== null
							? [
									Number(oklch[1]),
									Number(oklch[2]) * Math.cos((Number(oklch[3]) * Math.PI) / 180),
									Number(oklch[2]) * Math.sin((Number(oklch[3]) * Math.PI) / 180),
								]
							: [Number(oklab?.[1]), Number(oklab?.[2]), Number(oklab?.[3])];
					const l = (L + 0.3963377774 * a + 0.2158037573 * b) ** 3;
					const m = (L - 0.1055613458 * a - 0.0638541728 * b) ** 3;
					const s = (L - 0.0894841775 * a - 1.291485548 * b) ** 3;
					return [
						Math.min(1, Math.max(0, 4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s)),
						Math.min(1, Math.max(0, -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s)),
						Math.min(1, Math.max(0, -0.0041960863 * l - 0.7034186147 * m + 1.707614701 * s)),
					];
				}
				const toLinear = (c: number): number =>
					c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
				const srgb = /color\(srgb ([\d.]+) ([\d.]+) ([\d.]+)/.exec(value);
				if (srgb !== null) {
					return [toLinear(Number(srgb[1])), toLinear(Number(srgb[2])), toLinear(Number(srgb[3]))];
				}
				const rgb = /rgba?\(([\d.]+),?\s*([\d.]+),?\s*([\d.]+)/.exec(value);
				if (rgb !== null) {
					return [
						toLinear(Number(rgb[1]) / 255),
						toLinear(Number(rgb[2]) / 255),
						toLinear(Number(rgb[3]) / 255),
					];
				}
				throw new Error(`cannot parse colour ${value}`);
			};
			const luminance = ([r, g, b]: [number, number, number]): number =>
				0.2126 * r + 0.7152 * g + 0.0722 * b;
			let ground: Element | null = link;
			let background = "rgba(0, 0, 0, 0)";
			while (ground !== null && /rgba\(0, 0, 0, 0\)|transparent/.test(background)) {
				background = getComputedStyle(ground).backgroundColor;
				ground = ground.parentElement;
			}
			const foreground = luminance(linear(getComputedStyle(link).color));
			const behind = luminance(linear(background));
			const [light, dark] = foreground > behind ? [foreground, behind] : [behind, foreground];
			return (light + 0.05) / (dark + 0.05);
		});
	expect(contrast).toBeGreaterThanOrEqual(4.5);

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
		const shots = process.env.UDL_E2E_SHOTS?.trim();
		if (shots) {
			mkdirSync(shots, { recursive: true });
			await page.screenshot({
				path: `${shots}/45.21-${testInfo.project.name}-${size}.png`,
				fullPage: true,
			});
		}
	}
	await page.setViewportSize({ width: 1280, height: 900 });

	// (A command copies without its $ prompt, and a console block copies only its commands.)
	const commandBlocks = thread.locator(".udl-code-command");
	await commandBlocks.nth(0).getByRole("button", { name: "Copy code block" }).click();
	await expect(commandBlocks.nth(0).getByRole("button", { name: "Copied" })).toBeVisible();
	expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(LONG_COMMAND);
	await commandBlocks.nth(1).getByRole("button", { name: "Copy code block" }).click();
	await expect
		.poll(() => page.evaluate(() => navigator.clipboard.readText()))
		.toBe("udl status\nudl orch list");

	// (Inline code copies on a click too.)
	await thread.getByText("make check", { exact: true }).click();
	await expect.poll(() => page.evaluate(() => navigator.clipboard.readText())).toBe("make check");
	await call(page, "answer", { project: "udl", key, answer: "Looks right" });
});
