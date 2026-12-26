import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.33: the dashboard's "Latest" section. Reports are written through the API, the page goes
 * back and forth between them, and a fourth appears by itself while it reads an older one.
 */

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

const written: string[] = [];

test.afterEach(async ({ page }) => {
	for (const id of written.splice(0)) {
		try {
			await call(page, "delete_report", { id });
		} catch {
			// (The page may be gone after a failure.)
		}
	}
});

async function writeReport(page: Page, text: string): Promise<string> {
	const made = (await call(page, "report", { project: "udl", text })) as { id?: string };
	expect(made.id, "the report has an id").toBeTruthy();
	const id = made.id ?? "";
	written.push(id);
	return id;
}

async function openLatest(page: Page, width: number): Promise<void> {
	await page.setViewportSize({ width, height: width === 360 ? 800 : 900 });
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
}

async function picture(page: Page, width: number, theme: string, part = ""): Promise<void> {
	const shots = process.env.UDL_E2E_SHOTS?.trim();
	if (!shots) {
		return;
	}
	mkdirSync(shots, { recursive: true });
	await page.screenshot({
		path: `${shots}/45.33-latest-${width}-${theme}${part === "" ? "" : `-${part}`}.png`,
		fullPage: true,
	});
}

test("the dashboard opens with the newest report and stays on an older one when another arrives", async ({
	page,
}, testInfo) => {
	await openLatest(page, 1280);
	const stamp = Date.now();
	const first = `## Summary one ${stamp}\n\nThe first report.`;
	const second = `## Summary two ${stamp}\n\nThe second report.`;
	const third = `## Summary three ${stamp}\n\nThe third report.`;
	await writeReport(page, first);
	await writeReport(page, second);
	await writeReport(page, third);

	const latest = page.locator('[aria-label="Latest"]');
	await expect(latest).toBeVisible({ timeout: 15_000 });
	await expect(latest).toContainText(`Summary three ${stamp}`);
	await expect(latest).toContainText("1 of 3");
	await picture(page, 1280, testInfo.project.name, "first");

	await latest.getByRole("button", { name: "Older", exact: true }).click();
	await expect(latest).toContainText(`Summary two ${stamp}`);
	await expect(latest).toContainText("2 of 3");
	await picture(page, 1280, testInfo.project.name, "second");

	const fourth = `## Summary four ${stamp}\n\nThe fourth report.`;
	await writeReport(page, fourth);
	await expect(latest).toContainText("1 new", { timeout: 15_000 });
	await expect(latest).toContainText(`Summary two ${stamp}`);
	await latest.getByRole("button", { name: /Newest/ }).click();
	await expect(latest).toContainText(`Summary four ${stamp}`);
	await expect(latest).toContainText("1 of 4");

	const heading = page.getByRole("heading", { level: 1, name: "Dashboard" });
	const stats = page.locator(".stats").first();
	const [headingBox, cardBox, statsBox] = await Promise.all([
		heading.boundingBox(),
		latest.boundingBox(),
		stats.boundingBox(),
	]);
	expect(headingBox).not.toBeNull();
	expect(cardBox).not.toBeNull();
	expect(statsBox).not.toBeNull();
	const above = (cardBox?.y ?? 0) - ((headingBox?.y ?? 0) + (headingBox?.height ?? 0));
	const below = (statsBox?.y ?? 0) - ((cardBox?.y ?? 0) + (cardBox?.height ?? 0));
	expect(above).toBeGreaterThan(8);
	expect(Math.abs(above - below)).toBeLessThanOrEqual(4);

	await picture(page, 1280, testInfo.project.name);
});

test("at 360 an older report stays while a new one arrives and a table does not scroll sideways", async ({
	page,
}, testInfo) => {
	await openLatest(page, 360);
	const stamp = Date.now();
	const first = `## First ${stamp}\n\n| Name | Value |\n| --- | --- |\n| one | a very long value that should stay inside the card |`;
	const second = `## Second ${stamp}\n\nThe second report.`;
	const third = `## Third ${stamp}\n\nThe third report.`;
	await writeReport(page, first);
	await writeReport(page, second);
	await writeReport(page, third);

	const latest = page.locator('[aria-label="Latest"]');
	await expect(latest).toBeVisible({ timeout: 15_000 });
	await expect(latest).toContainText(`Third ${stamp}`);
	await picture(page, 360, testInfo.project.name, "first");

	const titleBox = await latest.getByRole("heading", { name: "Latest" }).boundingBox();
	const dateBox = await latest.getByLabel("Go to a day").boundingBox();
	const olderBox = await latest.getByRole("button", { name: "Older", exact: true }).boundingBox();
	const newerBox = await latest.getByRole("button", { name: "Newer", exact: true }).boundingBox();
	expect(dateBox?.width ?? 0).toBeGreaterThanOrEqual(144);
	expect(Math.abs((titleBox?.y ?? 0) - (dateBox?.y ?? 0))).toBeLessThan(24);
	expect(Math.abs((olderBox?.y ?? 0) - (newerBox?.y ?? 0))).toBeLessThan(8);
	expect((dateBox?.y ?? 0) + (dateBox?.height ?? 0)).toBeLessThanOrEqual(olderBox?.y ?? 0);

	await latest.getByRole("button", { name: "Older", exact: true }).click();
	await expect(latest).toContainText(`Second ${stamp}`);
	await expect(latest.getByRole("button", { name: "Newest", exact: true })).toBeVisible();
	await picture(page, 360, testInfo.project.name, "second");

	const fourth = `## Fourth ${stamp}\n\nThe fourth report.`;
	await writeReport(page, fourth);
	await expect(latest).toContainText("1 new", { timeout: 15_000 });
	await expect(latest).toContainText(`Second ${stamp}`);
	const newestBox = await latest.getByRole("button", { name: "Newest", exact: true }).boundingBox();
	const articleBox = await latest.locator("article").first().boundingBox();
	expect((newestBox?.y ?? 0) + (newestBox?.height ?? 0)).toBeLessThanOrEqual(articleBox?.y ?? 0);
	expect(Math.abs((newestBox?.y ?? 0) - (titleBox?.y ?? 0))).toBeLessThan(24);
	expect((newestBox?.x ?? 0) + (newestBox?.width ?? 0)).toBeLessThanOrEqual(dateBox?.x ?? 0);

	await latest.getByRole("button", { name: /Newest/ }).click();
	await expect(latest).toContainText(`Fourth ${stamp}`);
	await latest.getByRole("button", { name: "Older", exact: true }).click();
	await latest.getByRole("button", { name: "Older", exact: true }).click();
	await latest.getByRole("button", { name: "Older", exact: true }).click();
	await expect(latest.getByRole("table")).toBeVisible();
	const overflow = await page.evaluate(() => ({
		document: document.documentElement.scrollWidth,
		window: window.innerWidth,
	}));
	expect(overflow.document).toBeLessThanOrEqual(overflow.window);
	await picture(page, 360, testInfo.project.name);
});
