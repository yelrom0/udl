import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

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

test.afterEach(async ({ page }) => {
	for (const key of opened.get(page) ?? []) {
		await call(page, "move_task", { project: "udl", key, to: "cancelled" });
	}
	opened.delete(page);
});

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

/** The tasks each page seeded and still open: moved aside after its test so later runs see none. */
const opened = new WeakMap<Page, string[]>();

/** What this run seeded: its own feature, its merged tasks and the one still open. */
interface Seeded {
	readonly feature: string;
	readonly merged: readonly string[];
	readonly open: string;
}

/** A project, a feature with three sized tasks, two of them merged. */
async function seed(page: Page, run: string): Promise<Seeded> {
	// (A page first: a write says where it comes from, and that is the server's own address.)
	await gotoWorkspace(page, "/ui/");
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
	opened.set(page, [...(opened.get(page) ?? []), open]);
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
		forecast: { likely: string } | null;
		series: { merged: number }[];
		features: { key: string }[];
	};

	await gotoWorkspace(page, "/ui/p/orch/progress");

	// (The burn-up: its lines, today, and the forecast's own date on the chart.)
	await expect(named(page, "The burn-up's lines")).toBeVisible();
	// (The four numbers, and the forecast one is the answer's own day — or none at all when
	// udl gives none (45.19: no enabled agent has worked hours to learn from). A stat is a
	// fieldset, named by its legend.)
	const forecast = page.getByRole("group", { name: "Forecast" });
	if (answer.forecast === null) {
		await expect(forecast.getByText("–")).toBeVisible();
		await expect(forecast.getByText(/no forecast yet/)).toBeVisible();
		await expect(page.locator('.udl-plugin-slot [aria-label="forecast"]')).toHaveCount(0);
	} else {
		const likely = dayLabel(answer.forecast.likely);
		await expect(
			page.locator(`.udl-plugin-slot [aria-label="The burn-up's lines"]`).first().getByText(likely),
		).toBeVisible();
		await expect(forecast.getByText(likely)).toBeVisible();
		await expect(forecast.getByText(/points left/)).toBeVisible();
	}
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

test("the Tasks card counts the tasks and links to the board at every width (45.24)", async ({
	page,
}, testInfo) => {
	await seed(page, `${testInfo.project.name}-tasks`);
	await gotoWorkspace(page, "/ui/p/orch/progress?project=udl");

	const card = named(page, "Tasks");
	await expect(card).toBeVisible();
	await expect(card.getByText(/^\d+ of \d+ done$/)).toBeVisible();
	const openLink = card.getByRole("link", { name: /open/ });
	await expect(openLink).toBeVisible();
	await expect(openLink).toHaveAttribute("href", /state=open/);
	for (const size of [
		{ width: 1280, height: 900 },
		{ width: 360, height: 800 },
	]) {
		await page.setViewportSize(size);
		await expect(card).toBeVisible();
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
			`width ${size.width}`,
		).toBe(true);
		expect(await card.evaluate((node) => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
	}
	await page.setViewportSize({ width: 1280, height: 900 });
	await openLink.click();
	await expect(page).toHaveURL(/\/p\/orch\/board\?.*state=open/);
	await expect(page.getByLabel("State", { exact: true })).toHaveValue("open");
});

test("the burn-up stays beside the numbers with every task state at 1280x720 and 1440x900 (45.24)", async ({
	page,
}, testInfo) => {
	const { feature } = await seed(page, `${testInfo.project.name}-fold`);
	const states = [
		"queued",
		"in_progress",
		"blocked",
		"ready",
		"merged",
		"done",
		"moved",
		"cancelled",
	];
	for (const [index, state] of states.entries()) {
		const key = `${feature}.${index + 4}`;
		await call(page, "set_task", {
			project: "udl",
			key,
			feature,
			title: `In ${state}`,
			size: "M",
		});
		await call(page, "move_task", { project: "udl", key, to: state });
		if (state !== "cancelled") {
			opened.set(page, [...(opened.get(page) ?? []), key]);
		}
	}
	await gotoWorkspace(page, "/ui/p/orch/progress?project=udl");
	const chart = named(page, "The burn-up's chart");
	const card = named(page, "Tasks");
	for (const viewport of [
		{ width: 1280, height: 720 },
		{ width: 1440, height: 900 },
	]) {
		await page.setViewportSize(viewport);
		await expect(chart).toBeVisible();
		await expect(card).toBeVisible();
		const chartBox = await chart.boundingBox();
		const cardBox = await card.boundingBox();
		expect(chartBox, "chart box").not.toBeNull();
		expect(cardBox, "Tasks card box").not.toBeNull();
		const middle = (chartBox?.y ?? 0) + (chartBox?.height ?? 0) / 2;
		expect(middle, `chart middle at ${viewport.width}x${viewport.height}`).toBeGreaterThanOrEqual(
			0,
		);
		expect(middle, `chart middle at ${viewport.width}x${viewport.height}`).toBeLessThan(
			viewport.height,
		);
		expect(
			cardBox?.y ?? Infinity,
			`Tasks head at ${viewport.width}x${viewport.height}`,
		).toBeLessThan(viewport.height);
		expect(await page.evaluate(() => window.scrollY)).toBe(0);
	}
});

test("the progress page keeps the project, the range and the series in the URL (29.11, 45.5)", async ({
	page,
}, testInfo) => {
	await seed(page, `${testInfo.project.name}-b`);

	await gotoWorkspace(page, "/ui/p/orch/progress?project=udl");

	await expect(named(page, "Burn-up")).toBeVisible();
	// (The header's project menu decides; the page has none of its own.)
	await expect(page.getByLabel("Project")).toHaveCount(0);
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
	await page.keyboard.press("Enter");
	const day = page.locator('.udl-plugin-slot section[aria-label^="Merged on "]');
	await expect(day).toBeVisible();
	await expect(day.getByRole("link", { name: new RegExp(merged[0] ?? "") })).toBeVisible();
	await page.keyboard.press("ArrowLeft");
	await expect(named(page, "The burn-up's readout")).toContainText("merged");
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
		await page.touchscreen.tap(box.x + box.width * 0.5, box.y + box.height / 2);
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
		title: "A merged task whose title is long enough to wrap onto more than one line in the table",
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

test("the pointer over three days matches the table's rows (45.5)", async ({ page }, testInfo) => {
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

/** The y of a polyline at x, linearly between its points (its last y past the end). */
function lineYAt(points: string, x: number): number {
	const pairs = points
		.trim()
		.split(/\s+/)
		.map((one) => one.split(",").map(Number) as [number, number]);
	if (pairs.length === 0) {
		throw new Error("an empty line");
	}
	for (let index = 0; index < pairs.length - 1; index += 1) {
		const [x1, y1] = pairs[index] as [number, number];
		const [x2, y2] = pairs[index + 1] as [number, number];
		if (x >= x1 && x <= x2 && x2 !== x1) {
			return y1 + ((x - x1) / (x2 - x1)) * (y2 - y1);
		}
	}
	const last = pairs[pairs.length - 1] as [number, number];
	return last[1];
}

test("the chosen day's numbers sit on their lines, in the past, today and the forecast (45.5)", async ({
	page,
}, testInfo) => {
	await seed(page, `${testInfo.project.name}-lines`);
	await page.route("**/plugins/orch/progress", async (route) => {
		const response = await route.fetch();
		const answer = (await response.json()) as {
			series: { day: string; points: number }[];
			points?: number;
			merged?: number;
			forecast: { unsized?: number } | null;
		};
		const today = new Date(`${answer.series.at(-1)?.day ?? ""}T00:00:00Z`);
		// (More open work, so the scope line is well above the merged line and the forecast runs on.)
		const scope = Math.max(
			answer.series.at(-1)?.points ?? 0,
			answer.points ?? 0,
			(answer.merged ?? 0) + 400,
		);
		const at = (days: number) =>
			new Date(today.getTime() + days * 86_400_000).toISOString().replace(".000Z", "Z");
		await route.fulfill({
			response,
			json: {
				...answer,
				points: scope,
				// (A history whose scope was already there, so the two lines are apart in the past.)
				series: answer.series.map((one) => ({ ...one, points: scope })),
				forecast: {
					likely: at(4),
					early: at(2),
					late: at(6),
					unsized: answer.forecast?.unsized ?? 0,
				},
			},
		});
	});
	try {
		for (const size of [
			{ width: 1280, height: 900 },
			{ width: 390, height: 844 },
		]) {
			await page.setViewportSize(size);
			await page.goto("/ui/p/orch/progress?project=udl");
			const chart = named(page, "The burn-up's chart");
			await chart.focus();
			const checks: { name: string; merged: number; scope: number; legend: string }[] = [];
			const check = async (name: string) => {
				const found = await named(page, "The burn-up's lines").evaluate((svg) => {
					const cross = svg.querySelector('line[aria-label="crosshair"]');
					const x = Number(cross?.getAttribute("x1") ?? Number.NaN);
					const texts = Array.from(svg.querySelectorAll("text"));
					const merged = texts.find(
						(one) =>
							one.getAttribute("font-weight") === "600" && /^\d+$/.test(one.textContent ?? ""),
					);
					const scope = texts.find((one) => one.textContent?.startsWith("scope "));
					const points = (label: string) =>
						svg.querySelector(`polyline[aria-label="${label}"]`)?.getAttribute("points") ?? "";
					return {
						x,
						mergedY: Number(merged?.getAttribute("y") ?? Number.NaN),
						scopeY: Number(scope?.getAttribute("y") ?? Number.NaN),
						merged: points("merged"),
						forecast: points("forecast"),
						scope: points("scope"),
					};
				});
				const legend =
					(await page
						.getByRole("group", { name: /^Merged|^Expected/ })
						.locator("legend")
						.textContent()) ?? "";
				const mergedLine = legend.startsWith("Expected") ? found.forecast : found.merged;
				const scopeLine = found.scope;
				expect(Math.abs(found.x), name).toBeGreaterThan(0);
				expect(
					Math.abs(lineYAt(mergedLine, found.x) - found.mergedY - 8),
					`${name} merged`,
				).toBeLessThan(1.5);
				expect(
					Math.abs(lineYAt(scopeLine, found.x) - found.scopeY - 6),
					`${name} scope`,
				).toBeLessThan(1.5);
				checks.push({ name, merged: found.mergedY, scope: found.scopeY, legend });
			};
			await page.keyboard.press("ArrowLeft");
			await check("past");
			await page.keyboard.press("ArrowRight");
			await check("today");
			await page.keyboard.press("ArrowRight");
			await page.keyboard.press("ArrowRight");
			await check("forecast");
			await page.keyboard.press("ArrowRight");
			await check("after forecast");
			expect(checks.some((one) => one.legend.startsWith("Expected by "))).toBe(true);
			expect(checks.some((one) => one.legend.startsWith("Merged by "))).toBe(true);
		}
	} finally {
		await page.unrouteAll({ behavior: "ignoreErrors" });
	}
});
