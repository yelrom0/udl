import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

// 45.17's long-text bug, and the header icons of 45.28 (questions) and 45.36 (actions): every line stays inside its pop-out at a
// computer's and a phone's width, in both themes, and the header's height does not move when
// the numbers change.
test.use({ storageState: SIGNED_IN });

const LONG_TITLE = `A question title that keeps going and going ${"x".repeat(140)}`;
const LONG_PATH = "~/.local/share/udl-agents/move/setup-account.sh";
const LONG_WORKSPACE = `long-workspace-${"w".repeat(60)}`;
const LONG_PROJECT = `long-project-${"p".repeat(60)}`;

function line(
	kind: string,
	key: string,
	title: string,
	project: string,
	extra: Record<string, unknown> = {},
): Record<string, unknown> {
	return {
		kind,
		key,
		title,
		project,
		blocking: false,
		since: "2026-12-26T00:00:00Z",
		task: kind === "merge" ? key : null,
		...extra,
	};
}

async function mockWaiting(
	page: Page,
	answer: (workspace: string) => { lines: Record<string, unknown>[] } | "failed",
): Promise<void> {
	await page.route("**/session/workspaces", (route) =>
		route.fulfill({
			json: { workspaces: ["default", LONG_WORKSPACE, "broken"] },
		}),
	);
	await page.route("**/plugins/orch/waiting*", async (route) => {
		const workspace = route.request().headers()["x-udl-workspace"] ?? "default";
		const got = answer(workspace);
		if (got === "failed") {
			await route.fulfill({ status: 500, json: { error: "connection refused" } });
			return;
		}
		await route.fulfill({ json: { lines: got.lines, updated_at: "2026-12-26T00:00:00Z" } });
	});
}

function longLines(workspace: string): { lines: Record<string, unknown>[] } | "failed" {
	if (workspace === "broken") {
		return "failed";
	}
	if (workspace === LONG_WORKSPACE) {
		return {
			lines: [line("question", "Q-long-ws", "A question from a long workspace", LONG_PROJECT)],
		};
	}
	return {
		lines: [
			line("question", "Q-long-title", LONG_TITLE, LONG_PROJECT, { blocking: true }),
			line("action", "A-no-task", "A to-do without a task", LONG_PROJECT),
			line("merge", "1.1", LONG_TITLE, LONG_PROJECT),
			line("merge", "1.2", LONG_PATH, LONG_PROJECT),
		],
	};
}

async function openPopout(page: Page, label: RegExp, panelName: string): Promise<void> {
	const button = page.getByRole("button", { name: label });
	await expect(button).toBeVisible();
	await button.click();
	await expect(page.getByRole("dialog", { name: panelName })).toBeVisible();
}

async function expectInside(page: Page, panelName: string): Promise<void> {
	const panel = page.getByRole("dialog", { name: panelName });
	const box = await panel.boundingBox();
	expect(box).not.toBeNull();
	if (box === null) {
		return;
	}
	const view = page.viewportSize();
	expect(view).not.toBeNull();
	if (view !== null) {
		expect(box.x).toBeGreaterThanOrEqual(0);
		expect(box.x + box.width).toBeLessThanOrEqual(view.width + 0.5);
		expect(box.y).toBeGreaterThanOrEqual(0);
		expect(box.y + box.height).toBeLessThanOrEqual(view.height + 0.5);
	}
	const measured = await panel.evaluate((element) => {
		const frame = element.getBoundingClientRect();
		const lines = [...element.querySelectorAll("a, li")].map((one) => {
			const rect = one.getBoundingClientRect();
			return { right: rect.right, width: rect.width };
		});
		return {
			right: frame.right,
			lines,
			scrollsSideways: element.scrollWidth > element.clientWidth + 1,
		};
	});
	expect(measured.scrollsSideways).toBe(false);
	for (const one of measured.lines) {
		expect(one.right).toBeLessThanOrEqual(measured.right + 0.5);
	}
	const sideways = await page.evaluate(
		() => document.documentElement.scrollWidth > window.innerWidth + 1,
	);
	expect(sideways).toBe(false);
}

test("the three icons' pop-outs keep long text inside the window at computer and phone width, in both themes", async ({
	page,
}) => {
	await mockWaiting(page, longLines);
	for (const width of [1280, 360]) {
		await page.setViewportSize({ width, height: width === 360 ? 800 : 900 });
		await gotoWorkspace(page, "/ui/");
		const theme = await page.evaluate(
			() => document.documentElement.getAttribute("data-theme") ?? "light",
		);
		await expect(page.getByRole("button", { name: "2 notifications" })).toBeVisible();
		await expect(
			page.getByRole("button", { name: "2 questions wait for an answer" }),
		).toBeVisible();

		await openPopout(page, /2 notifications/, "Notifications");
		await expectInside(page, "Notifications");
		const longTitle = page.getByText(LONG_TITLE);
		await expect(longTitle).toHaveAttribute("title", LONG_TITLE);
		const titleBox = await longTitle.evaluate((element) => {
			const style = getComputedStyle(element);
			const rect = element.getBoundingClientRect();
			return {
				height: rect.height,
				lineHeight: Number.parseFloat(style.lineHeight),
				scrollWidth: element.scrollWidth,
				clientWidth: element.clientWidth,
			};
		});
		expect(titleBox.height).toBeLessThanOrEqual(titleBox.lineHeight * 2 + 2);
		expect(titleBox.height).toBeGreaterThan(titleBox.lineHeight * 1.5);
		expect(titleBox.scrollWidth).toBeLessThanOrEqual(titleBox.clientWidth + 1);
		const longPath = page.getByText(LONG_PATH);
		const pathBox = await longPath.evaluate((element) => {
			const style = getComputedStyle(element);
			const rect = element.getBoundingClientRect();
			return {
				height: rect.height,
				lineHeight: Number.parseFloat(style.lineHeight),
				scrollWidth: element.scrollWidth,
				clientWidth: element.clientWidth,
			};
		});
		expect(pathBox.height).toBeLessThanOrEqual(pathBox.lineHeight * 2 + 2);
		expect(pathBox.height).toBeGreaterThan(pathBox.lineHeight * 1.5);
		expect(pathBox.scrollWidth).toBeLessThanOrEqual(pathBox.clientWidth + 1);
		await expect(page.getByText("broken couldn't be read")).toBeVisible();
		const shots = process.env.UDL_E2E_SHOTS?.trim();
		if (shots) {
			mkdirSync(shots, { recursive: true });
			await page.screenshot({ path: `${shots}/45.17-final-bell-${width}-${theme}.png` });
		}

		await openPopout(page, /2 questions wait for an answer/, "Questions");
		await expectInside(page, "Questions");
		await expect(page.getByRole("link", { name: "All questions" })).toBeVisible();
		if (shots) {
			await page.screenshot({ path: `${shots}/45.17-final-questions-${width}-${theme}.png` });
		}

		await openPopout(page, /1 thing for you to do/, "To action");
		await expectInside(page, "To action");
		await expect(page.getByRole("link", { name: "A-no-task" })).toBeVisible();
		await expect(page.getByRole("link", { name: "All actions" })).toBeVisible();
		if (shots) {
			await page.screenshot({ path: `${shots}/45.36-actions-${width}-${theme}.png` });
		}
		await page.keyboard.press("Escape");
		await expect(page.getByRole("dialog")).toHaveCount(0);
	}
});

test("following a line closes the pop-out and does not put the focus back on its button", async ({
	page,
}) => {
	await mockWaiting(page, longLines);
	await gotoWorkspace(page, "/ui/");
	const button = page.getByRole("button", { name: "2 notifications" });
	await button.click();
	const panel = page.getByRole("dialog", { name: "Notifications" });
	await expect(panel).toBeVisible();
	await panel.getByRole("link", { name: "The inbox" }).click();
	await expect(page.getByRole("dialog")).toHaveCount(0);
	const focused = await page.evaluate(() => document.activeElement?.getAttribute("aria-label"));
	expect(focused).not.toBe("2 notifications");
});

test("the header's height does not move when the numbers change from zero to 120", async ({
	page,
}) => {
	let mode: "none" | "many" = "none";
	await page.route("**/session/workspaces", (route) =>
		route.fulfill({ json: { workspaces: ["default"] } }),
	);
	await page.route("**/plugins/orch/waiting*", async (route) => {
		const lines =
			mode === "none"
				? []
				: Array.from({ length: 120 }, (_, index) =>
						line("question", `Q-${index + 1}`, `Question ${index + 1}`, "p", {
							since: `2026-12-26T00:${String(index % 60).padStart(2, "0")}:00Z`,
						}),
					).concat(
						Array.from({ length: 120 }, (_, index) =>
							line("merge", `1.${index + 1}`, `Pull ${index + 1}`, "p"),
						),
					);
		await route.fulfill({ json: { lines, updated_at: "2026-12-26T00:00:00Z" } });
	});
	for (const width of [1280, 360]) {
		mode = "none";
		await page.setViewportSize({ width, height: 800 });
		await gotoWorkspace(page, "/ui/");
		await expect(page.getByRole("button", { name: "No notifications" })).toBeVisible();
		await expect(
			page.getByRole("button", { name: "No questions wait for an answer" }),
		).toBeVisible();
		const before = await page.locator("header.udl-header").boundingBox();
		expect(before).not.toBeNull();

		mode = "many";
		await page.reload();
		await expect(page.getByRole("button", { name: "120 notifications" })).toBeVisible();
		await expect(
			page.getByRole("button", { name: "120 questions wait for an answer" }),
		).toBeVisible();
		await expect(page.getByText("99+")).toHaveCount(2);
		const after = await page.locator("header.udl-header").boundingBox();
		expect(after).not.toBeNull();
		if (before !== null && after !== null) {
			expect(Math.abs(after.height - before.height)).toBeLessThanOrEqual(0.5);
			expect(Math.abs(after.width - before.width)).toBeLessThanOrEqual(0.5);
		}
		const sideways = await page.evaluate(
			() => document.documentElement.scrollWidth > window.innerWidth + 1,
		);
		expect(sideways).toBe(false);
	}
});
