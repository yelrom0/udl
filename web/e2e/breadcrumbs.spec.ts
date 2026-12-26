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

test("an orchestrator page's breadcrumb has its separators", async ({ page }, testInfo) => {
	await seed(page, `${testInfo.project.name}-sep`);
	await gotoWorkspace(page, `/ui/p/orch/tasks/e2e-bc-${testInfo.project.name}-sep.1?project=udl`);
	const nav = page.getByRole("navigation", { name: "Breadcrumb" });
	await expect(nav).toBeVisible();
	const items = nav.locator("li");
	expect(await items.count()).toBeGreaterThanOrEqual(2);
	const separator = await items.nth(1).evaluate((element) => {
		const style = getComputedStyle(element, "::before");
		return {
			content: style.content,
			width: style.width,
			borderTop: style.borderTopStyle,
		};
	});
	expect(separator.content).not.toBe("none");
	expect(separator.content).not.toBe("normal");
	expect(separator.width).not.toBe("auto");
	expect(separator.borderTop).toBe("solid");
});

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
		const key = href.split("/questions/")[1] ?? "";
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
