import { expect, type Page, test } from "@playwright/test";
import { SIGNED_IN } from "./helpers";

/**
 * 29.11's proof, in a real browser: the progress page draws the burn-up of a project's history,
 * its four numbers, each feature's share, the tasks merged lately and the hours a point has
 * cost each model — and the forecast on it is the date udl's own answer gives.
 *
 * The e2e server runs the real orchestrator plugin on a SQLite database with automations off, so
 * `orch_progress` here is the one a person reads: two sized tasks merged today, and one still
 * open, which is what the forecast is made from.
 */

test.use({ storageState: SIGNED_IN });

/** The page's own element, by its accessible name (`section[aria-label]`), in its shadow root. */
function named(page: Page, name: string) {
	return page.locator(`.udl-plugin-slot [aria-label="${name}"]`).first();
}

/** One of the plugin's operations, through the API, the way a page calls it. */
async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

/** What this run seeded: its own feature, its merged tasks and the one still open. */
interface Seeded {
	readonly feature: string;
	readonly merged: readonly string[];
	readonly open: string;
}

/** A project, a feature with three sized tasks, two of them merged. */
async function seed(page: Page, run: string): Promise<Seeded> {
	// (A page first: a write says where it comes from, and that is the server's own address.)
	await page.goto("/ui/");
	const feature = `e2e-${run}`;
	const merged = [`${feature}.1`, `${feature}.2`];
	const open = `${feature}.3`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", {
		project: "udl",
		key: feature,
		title: "A feature worth measuring",
	});
	for (const [index, key] of merged.entries()) {
		await call(page, "set_task", {
			project: "udl",
			key,
			feature,
			title: `Merged ${index + 1}`,
			size: index === 0 ? "M" : "L",
		});
		// (A person may move a task anywhere: `merged` is the state the burn-up counts.)
		await call(page, "move_task", { project: "udl", key, to: "merged" });
	}
	await call(page, "set_task", {
		project: "udl",
		key: open,
		feature,
		title: "Still to do",
		size: "M",
	});
	return { feature, merged, open };
}

/** A day as the page writes it (`Sun 29 Nov`), from what udl's answer says. */
function dayLabel(iso: string): string {
	const months = [
		"Jan",
		"Feb",
		"Mar",
		"Apr",
		"May",
		"Jun",
		"Jul",
		"Aug",
		"Sep",
		"Oct",
		"Nov",
		"Dec",
	];
	const weekdays = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
	const day = new Date(iso);
	return `${weekdays[day.getUTCDay()]} ${day.getUTCDate()} ${months[day.getUTCMonth()]}`;
}

test("the progress page draws the burn-up, and the forecast udl gives (29.11)", async ({
	page,
}, testInfo) => {
	// (Its own feature: the two tests share one database, and a task already merged cannot merge
	// again.)
	const { feature, merged } = await seed(page, `${testInfo.project.name}-a`);
	const answer = (await call(page, "progress", { project: "udl" })) as {
		forecast: { likely: string };
		series: { merged: number }[];
		features: { key: string }[];
	};
	const likely = dayLabel(answer.forecast.likely);

	await page.goto("/ui/p/orch/progress");

	// (The burn-up: its lines, today, and the forecast's own date on the chart.)
	await expect(named(page, "The burn-up's lines")).toBeVisible();
	await expect(
		page.locator(`.udl-plugin-slot [aria-label="The burn-up's lines"]`).first().getByText(likely),
	).toBeVisible();
	// (The four numbers, and the forecast one is the answer's own day.)
	// (A stat is a fieldset, named by its legend.)
	const forecast = page.getByRole("group", { name: "Forecast" });
	await expect(forecast.getByText(likely)).toBeVisible();
	await expect(forecast.getByText(/points left/)).toBeVisible();
	// (Each feature's share, and the tasks merged lately.)
	// (Its own feature's row: the database holds every run's, so the key is what is asked for.)
	const row = named(page, "By feature").locator("li").filter({ hasText: feature });
	await expect(row.getByText("A feature worth measuring")).toBeVisible();
	const recent = named(page, "Recently merged");
	for (const key of merged) {
		await expect(recent.getByText(key, { exact: true })).toBeVisible();
	}
	// (And what a point costs the models udl knows.)
	await expect(named(page, "Hours per point")).toBeVisible();
});

test("the progress page keeps the project, the range and the series in the URL (29.11, 45.5)", async ({
	page,
}, testInfo) => {
	await seed(page, `${testInfo.project.name}-b`);

	await page.goto("/ui/p/orch/progress?project=udl");

	await expect(named(page, "Burn-up")).toBeVisible();
	await expect(page.getByLabel("Project")).toHaveValue("udl");
	await page.getByLabel("Range", { exact: true }).selectOption("2w");
	await expect(page).toHaveURL(/range=2w/);
	await expect(named(page, "Burn-up")).toBeVisible();
	await expect(page.getByRole("group", { name: "Forecast" })).toBeVisible();
	await page.getByRole("checkbox", { name: "Scope" }).uncheck();
	await expect(page).toHaveURL(/series=merged,forecast/);
	await expect(page.locator('.udl-plugin-slot [aria-label="scope"]')).toHaveCount(0);
	await expect(page.locator(".text-error")).toHaveCount(0);
});

test("the burn-up can be questioned with the keyboard alone (45.5)", async ({ page }, testInfo) => {
	const { merged } = await seed(page, `${testInfo.project.name}-c`);
	await page.goto("/ui/p/orch/progress?project=udl");

	const chart = named(page, "The burn-up's chart");
	await chart.focus();
	await page.keyboard.press("ArrowLeft");
	await expect(named(page, "The burn-up's readout")).toContainText("merged");
	await page.keyboard.press("End");
	await page.keyboard.press("Enter");
	const day = page.locator('.udl-plugin-slot section[aria-label^="Merged on "]');
	await expect(day).toBeVisible();
	await expect(day.getByRole("link", { name: new RegExp(merged[0] ?? "") })).toBeVisible();
});

test.describe("touch", () => {
	test.use({ hasTouch: true });

	test("the burn-up can be questioned by touch (45.5)", async ({ page }, testInfo) => {
		await seed(page, `${testInfo.project.name}-d`);
		await page.goto("/ui/p/orch/progress?project=udl");

		const svg = named(page, "The burn-up's lines");
		const box = await svg.boundingBox();
		if (box === null) {
			throw new Error("the burn-up is not drawn");
		}
		await page.touchscreen.tap(box.x + box.width - 4, box.y + box.height / 2);
		await expect(page.locator('.udl-plugin-slot section[aria-label^="Merged on "]')).toBeVisible();
	});
});
async function seedLong(page: Page, run: string): Promise<void> {
	await page.goto("/ui/");
	const feature = `e2e-long-${run}`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", {
		project: "udl",
		key: feature,
		title: "A feature with a long task",
	});
	const key = `${feature}.1`;
	await call(page, "set_task", {
		project: "udl",
		key,
		feature,
		title:
			"A merged task whose title is long enough to wrap onto more than one line in the table",
		size: "M",
	});
	await call(page, "move_task", { project: "udl", key, to: "merged" });
}

test("the hours stay on one line at every width, light and dark (45.5)", async ({
	page,
}, testInfo) => {
	await seedLong(page, `${testInfo.project.name}-hours`);
	for (const width of [1280, 1440, 1728, 390]) {
		await page.setViewportSize({ width, height: 900 });
		await page.goto("/ui/p/orch/progress?project=udl");
		await expect(named(page, "Recently merged")).toBeVisible();
		const cells = named(page, "Recently merged").locator("tbody td").filter({ hasText: /h$/ });
		expect(await cells.count()).toBeGreaterThan(0);
		for (const cell of await cells.all()) {
			const rects = await cell.evaluate((node) => {
				const range = document.createRange();
				range.selectNodeContents(node);
				return Array.from(range.getClientRects()).map((rect) => ({
					top: Math.round(rect.top),
					text: node.textContent,
				}));
			});
			expect(new Set(rects.map((one) => one.top)).size, JSON.stringify(rects)).toBe(1);
		}
		const noSideScroll = await page.evaluate(
			() => document.documentElement.scrollWidth <= window.innerWidth,
		);
		expect(noSideScroll, `width ${width}`).toBe(true);
	}
});

test("the pointer over three days matches the table's rows (45.5)", async ({
	page,
}, testInfo) => {
	await seed(page, `${testInfo.project.name}-days`);
	await page.goto("/ui/p/orch/progress?project=udl");
	const chart = named(page, "The burn-up's chart");
	const box = await chart.boundingBox();
	if (box === null) {
		throw new Error("the burn-up is not drawn");
	}
	const chosen: { day: string; value: string; bar: string }[] = [];
	for (const fraction of [0.25, 0.5, 0.75]) {
		await page.mouse.move(box.x + box.width * fraction, box.y + box.height / 2);
		const merged = page.getByRole("group", { name: /^Merged/ });
		const legend = await merged.locator("legend").textContent();
		const day = (legend ?? "").replace(/^Merged by /, "").trim();
		expect(day).not.toBe("");
		const value = ((await merged.locator("p").first().textContent()) ?? "").trim();
		const bar = await page.locator('progress[aria-label="Points merged"]').getAttribute("value");
		chosen.push({ day, value, bar: bar ?? "" });
	}
	expect(new Set(chosen.map((one) => one.day)).size).toBe(3);
	await page.getByRole("button", { name: "Show as a table" }).click();
	const table = page.locator('table[aria-label="The burn-up as a table"]');
	for (const one of chosen) {
		const row = table.locator("tbody tr").filter({ hasText: one.day }).first();
		await expect(row).toBeVisible();
		const total = ((await row.locator("td").nth(2).textContent()) ?? "").trim();
		expect(Number(one.value), one.day).toBe(Number(total));
		expect(Number(one.bar), one.day).toBe(Number(total));
	}
});
test("the burn-up goes back to today on leaving and on Escape (45.5)", async ({
	page,
}, testInfo) => {
	await seed(page, `${testInfo.project.name}-back`);
	await page.goto("/ui/p/orch/progress?project=udl");
	const chart = named(page, "The burn-up's chart");
	const box = await chart.boundingBox();
	if (box === null) {
		throw new Error("the burn-up is not drawn");
	}
	await page.mouse.move(box.x + box.width * 0.4, box.y + box.height / 2);
	await expect(page.getByRole("group", { name: /^Merged by / })).toBeVisible();
	await page.mouse.move(5, 5);
	await expect(page.getByRole("group", { name: "Merged", exact: true })).toBeVisible();
	await chart.focus();
	await page.keyboard.press("ArrowLeft");
	await expect(page.getByRole("group", { name: /^Merged by / })).toBeVisible();
	await page.keyboard.press("Escape");
	await expect(page.getByRole("group", { name: "Merged", exact: true })).toBeVisible();
});
