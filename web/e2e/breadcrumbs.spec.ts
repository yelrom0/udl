import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 45.14: breadcrumbs on the shell's own pages and the orchestrator's, the way back when the page
 * before is not on the trail, and one line on a phone (the middle crumbs shorten to `…`).
 */

test.use({ storageState: SIGNED_IN });

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

/** What a test opened: its tasks (cancelled) and questions (answered), also after a failure. */
interface Opened {
	readonly tasks: string[];
	readonly questions: string[];
}
const openedByPage = new WeakMap<Page, Opened>();
function opened(page: Page): Opened {
	let found = openedByPage.get(page);
	if (found === undefined) {
		found = { tasks: [], questions: [] };
		openedByPage.set(page, found);
	}
	return found;
}

test.afterEach(async ({ page }) => {
	const mine = openedByPage.get(page);
	if (mine === undefined) {
		return;
	}
	openedByPage.delete(page);
	const headers = { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin };
	for (const key of mine.tasks) {
		try {
			await page.request.post("/plugins/orch/move_task", {
				data: { project: "udl", key, to: "cancelled" },
				headers,
			});
		} catch {
			// (A page gone after a failure leaves nothing to cancel through it.)
		}
	}
	for (const key of mine.questions) {
		try {
			await page.request.post("/plugins/orch/answer", {
				data: { key, answer: "Yes" },
				headers,
			});
		} catch {
			// (Same: the test may have answered it already.)
		}
	}
});

async function seed(page: Page, run: string, title = `A breadcrumb task ${run}`): Promise<void> {
	await gotoWorkspace(page, "/ui/");
	const feature = `e2e-bc-${run}`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Breadcrumbs" });
	await call(page, "set_task", {
		project: "udl",
		key: `${feature}.1`,
		feature,
		title,
	});
	opened(page).tasks.push(`${feature}.1`);
}

async function expectSigns(page: Page): Promise<void> {
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav).toBeVisible();
	const crumbs = nav.locator("ul > li");
	const signs = nav.locator('ul > li > span[aria-hidden="true"]');
	await expect(crumbs.first()).toBeVisible();
	const count = await crumbs.count();
	expect(count).toBeGreaterThanOrEqual(2);
	await expect(signs).toHaveCount(count - 1);
	await expect(nav.locator("ul > span")).toHaveCount(0);
	for (const sign of await signs.all()) {
		await expect(sign).toHaveText("›");
		await expect(sign).toBeVisible();
	}
	for (const crumb of await crumbs.all()) {
		const before = await crumb.evaluate((element) => getComputedStyle(element, "::before").content);
		expect(["none", "normal"]).toContain(before);
	}
}

async function expectOneLine(page: Page, width: number): Promise<void> {
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	const parts = nav.locator("ul > *");
	const boxes = await parts.evaluateAll((elements) =>
		elements.map((element) => {
			const box = element.getBoundingClientRect();
			return { top: box.top, bottom: box.bottom, left: box.left, right: box.right };
		}),
	);
	expect(boxes.length).toBeGreaterThan(1);
	const first = boxes[0];
	expect(first).toBeDefined();
	if (first === undefined) {
		return;
	}
	const middle = (first.top + first.bottom) / 2;
	for (const box of boxes) {
		expect(Math.abs((box.top + box.bottom) / 2 - middle)).toBeLessThan(3);
		expect(box.left).toBeGreaterThanOrEqual(0);
		expect(box.right).toBeLessThanOrEqual(width + 1);
	}
	const frame = await nav.boundingBox();
	expect(frame).not.toBeNull();
	if (frame !== null) {
		expect(frame.x).toBeGreaterThanOrEqual(0);
		expect(frame.x + frame.width).toBeLessThanOrEqual(width + 1);
		expect(frame.height).toBeLessThan(80);
	}
}

for (const size of [
	{ name: "computer", width: 1280, height: 800 },
	{ name: "phone", width: 360, height: 780 },
] as const) {
	test(`breadcrumbs show one sign between each two crumbs on a shell page and Q&A (${size.name})`, async ({
		page,
	}, testInfo) => {
		await page.setViewportSize({ width: size.width, height: size.height });
		await seed(page, `${testInfo.project.name}-${size.name}-signs`);
		await gotoWorkspace(page, "/ui/");
		await gotoWorkspace(page, "/ui/accounts");
		await expectSigns(page);
		if (size.name === "phone") {
			await expectOneLine(page, size.width);
		}
		const shots = process.env.UDL_E2E_SHOTS?.trim();
		if (shots) {
			mkdirSync(shots, { recursive: true });
			const theme =
				(await page.evaluate(() => document.documentElement.getAttribute("data-theme"))) ??
				testInfo.project.name;
			await page.screenshot({
				path: `${shots}/45.17-final-breadcrumbs-${size.width}-${theme}.png`,
				fullPage: true,
			});
		}
		await gotoWorkspace(page, "/ui/");
		await gotoWorkspace(page, "/ui/p/orch/questions?project=udl");
		await expectSigns(page);
		if (size.name === "phone") {
			await expectOneLine(page, size.width);
		}
	});
}

test("a filtered board's project crumb goes back to what it was filtered to", async ({
	page,
}, testInfo) => {
	await seed(page, testInfo.project.name);
	await gotoWorkspace(page, "/ui/p/orch/board?project=udl&state=open");
	const taskLink = page.locator(
		`.udl-plugin-slot a[href*="/tasks/e2e-bc-${testInfo.project.name}.1"]`,
	);
	await expect(taskLink).toBeVisible();
	await taskLink.click();
	await expect(page).toHaveURL(/\/p\/orch\/tasks\//);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav).toBeVisible();
	await nav.getByRole("link", { name: "udl" }).click();
	await expect(page).toHaveURL(/\/p\/orch\/board/);
	await expect(page).toHaveURL(/state=open/);
	await expect(page.locator('.udl-plugin-slot select[aria-label="State"]')).toHaveValue("open");
});

test("from a page that is not on the trail, the page before is the way back", async ({
	page,
}, testInfo) => {
	await seed(page, `${testInfo.project.name}-arrow`);
	const asked = (await call(page, "ask", {
		project: "udl",
		task: `e2e-bc-${testInfo.project.name}-arrow.1`,
		title: `A question for the arrow ${testInfo.project.name}`,
		text: "",
		options: [],
		blocking: false,
	})) as { key?: string };
	if (asked.key !== undefined) {
		opened(page).questions.push(asked.key);
	}
	await gotoWorkspace(page, "/ui/");
	const bell = page.getByRole("button", { name: /thing(s)? wait(s)? on you|Nothing waits on you/ });
	await expect
		.poll(async () => Number((await bell.getAttribute("aria-label"))?.match(/^\d+/)?.[0] ?? "0"), {
			timeout: 15_000,
		})
		.toBeGreaterThan(0);
	await bell.click();
	const link = page.getByRole("link", { name: /^Q-/ }).first();
	await expect(link).toBeVisible();
	const href = await link.getAttribute("href");
	await link.click();
	await expect(page).toHaveURL(/\/p\/orch\/questions\//);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav.getByRole("link", { name: "← Dashboard" })).toBeVisible();
	await nav.getByRole("link", { name: "← Dashboard" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	if (href !== null) {
		const key = new URL(href, page.url()).pathname.split("/questions/")[1] ?? "";
		if (key !== "") {
			await call(page, "answer", { key, answer: "Yes" });
		}
	}
});

test("Settings → Accounts → the Settings crumb goes back to Settings", async ({ page }) => {
	await gotoWorkspace(page, "/ui/settings");
	await page
		.getByRole("navigation", { name: "Settings" })
		.getByRole("link", { name: "Accounts" })
		.click();
	await expect(page).toHaveURL(/\/accounts/);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav.getByRole("link", { name: "Settings" })).toBeVisible();
	await expect(nav.getByText("Accounts")).toBeVisible();
	await nav.getByRole("link", { name: "Settings" }).click();
	await expect(page).toHaveURL(/\/settings/);
	await expect(page.getByRole("heading", { level: 1, name: "Settings" })).toBeVisible();
});

test("the trail stays on one line on a phone, every link and the last crumb inside", async ({
	page,
}, testInfo) => {
	const long = `${"A very long task title that keeps going ".repeat(2)}end`;
	await seed(page, `${testInfo.project.name}-phone`, long);
	await page.setViewportSize({ width: 360, height: 780 });
	await gotoWorkspace(page, "/ui/");
	await gotoWorkspace(page, `/ui/p/orch/tasks/e2e-bc-${testInfo.project.name}-phone.1?project=udl`);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav).toBeVisible();
	await expect(nav.getByRole("link", { name: /^←/ })).toBeVisible();
	for (const link of await nav.getByRole("link").all()) {
		await expect(link).toBeInViewport({ ratio: 1 });
	}
	await expect(nav.locator('[aria-current="page"]')).toBeInViewport({ ratio: 1 });
	const box = await nav.boundingBox();
	expect(box).not.toBeNull();
	if (box !== null) {
		expect(box.x).toBeGreaterThanOrEqual(0);
		expect(box.x + box.width).toBeLessThanOrEqual(361);
		expect(box.height).toBeLessThan(80);
	}
});
