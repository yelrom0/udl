import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN, unique } from "./helpers";

// 45.10: one header over the whole page, on one line at every width, above the menu from
// 1024 px on; theme and signing out in the header from 1024 px on and at the menu's foot on a
// phone; everything with a name and a tooltip.
test.use({ storageState: SIGNED_IN });

/** Two unread entries, so the header's shield (45.46) is there in every test. */
const ACCESS_NEWS = [
	{
		id: "00000000-0000-4000-8000-000000000002",
		what: "signed_in_elsewhere",
		workspace: null,
		by: "Firefox on Linux",
		at: "2027-01-01T10:00:00Z",
		seen: false,
	},
	{
		id: "00000000-0000-4000-8000-000000000001",
		what: "role_changed",
		workspace: "default",
		by: "alice",
		at: "2027-01-01T09:00:00Z",
		seen: false,
	},
];

const WIDTHS = [320, 360, 390, 768, 1024, 1280, 1600] as const;

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

/** The question, task and feature each page opened: closed, cancelled and parked after its test,
 * so nothing is left open for the next one. */
const opened = new WeakMap<Page, { question: string; task: string; feature: string }>();

test.afterEach(async ({ page }) => {
	const mine = opened.get(page);
	if (mine === undefined) {
		return;
	}
	opened.delete(page);
	await call(page, "close_question", { project: "udl", key: mine.question, outcome: "withdrawn" });
	await call(page, "move_task", { project: "udl", key: mine.task, to: "cancelled" });
	await call(page, "set_feature", { project: "udl", key: mine.feature, status: "parked" });
});

async function prepare(page: Page, project: string): Promise<void> {
	const feature = unique(`hdr-${project}-f`);
	const task = `${feature}.1`;
	await page.route("**/auth/methods", (route) =>
		route.fulfill({ json: { people: true, oauth: true } }),
	);
	await page.route("**/auth/account", (route) =>
		route.fulfill({
			json: {
				user: {
					handle: "olga",
					display_name: "Olga",
					email: "olga@example.com",
					status: "active",
					hub_admin: true,
					default_workspace: "default",
				},
				ai_setup: {
					available: false,
					text: "",
					address: "",
					workspace: "default",
					hub: true,
					check_operation: "orch_get_me",
					programs: [],
				},
				memberships: [{ workspace: "default", role: "owner" }],
				passkeys: [],
				has_password: true,
				recovery_codes_left: 8,
				totp: { configured: true, confirmed: true },
				sessions: [],
				tokens: [],
				reads: [
					"events",
					"orch",
					"downloads",
					"sites",
					"chains",
					"subscriptions",
					"actions",
					"runs",
					"schedules",
					"ai",
				],
				manages: [],
				signed_in_with: "password",
			},
		}),
	);
	await page.route("**/hub/notices", (route) =>
		route.fulfill({ json: { notices: ACCESS_NEWS, unseen: ACCESS_NEWS.length } }),
	);
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "The board as columns" });
	await call(page, "set_task", {
		project: "udl",
		key: task,
		feature,
		title: "One header over the whole page, on one line",
	});
	const question = (await call(page, "ask", {
		task,
		title: "Which header?",
		text: "",
		options: [],
		blocking: false,
	})) as { key: string };
	opened.set(page, { question: question.key, task, feature });
}

async function board(page: Page, width: number, height: number): Promise<void> {
	await page.setViewportSize({ width, height });
	await gotoWorkspace(page, "/ui/p/orch/board?project=udl");
	await expect(
		page.getByRole("button", { name: "News about your access, 2 unread" }),
	).toBeVisible();
	await expect(
		page.getByRole("button", { name: /^\d+ questions? waits? for an answer$/ }),
	).toBeVisible();
}

async function activeName(page: Page): Promise<string> {
	return page.evaluate(() => {
		let active = document.activeElement as HTMLElement | null;
		while (
			active?.shadowRoot?.activeElement !== null &&
			active?.shadowRoot?.activeElement !== undefined
		) {
			active = active.shadowRoot.activeElement as HTMLElement;
		}
		return active?.getAttribute("aria-label") ?? active?.textContent?.trim() ?? "";
	});
}

test.beforeEach(async ({ page }, testInfo) => {
	await prepare(page, testInfo.project.name);
});

test("the header is one line over the whole page at every width, with nothing cut off or overlapping", async ({
	page,
}) => {
	const mine = opened.get(page);
	const extra = (await call(page, "ask", {
		task: mine?.task,
		title: "Which header, again?",
		text: "",
		options: [],
		blocking: false,
	})) as { key: string };
	try {
		for (const width of WIDTHS) {
			await board(page, width, 844);
			const measured = await page.evaluate(() => {
				const header = document.querySelector("header.udl-header");
				if (header === null) {
					return null;
				}
				const roots: Array<ParentNode> = [header];
				for (let index = 0; index < roots.length; index += 1) {
					const root = roots[index];
					for (const element of root.querySelectorAll("*")) {
						if (element.shadowRoot !== null) {
							roots.push(element.shadowRoot);
						}
					}
				}
				const items = roots
					.flatMap((root) => [...root.querySelectorAll("a, button, select")])
					.filter((element) => {
						const box = element.getBoundingClientRect();
						return box.width > 0 && box.height > 0;
					})
					.map((element) => {
						const box = element.getBoundingClientRect();
						const one = element as HTMLElement;
						return {
							label: element.getAttribute("aria-label") ?? element.textContent?.trim() ?? "",
							box: { x: box.x, y: box.y, width: box.width, height: box.height },
							fits: one.scrollWidth <= one.clientWidth + 1,
						};
					});
				const cutOff = roots
					.flatMap((root) => [...root.querySelectorAll("*")])
					.filter((node) => {
						const one = node as HTMLElement;
						const style = getComputedStyle(one);
						if (
							style.display === "none" ||
							style.visibility === "hidden" ||
							style.position === "absolute"
						) {
							return false;
						}
						return (
							one.scrollWidth > one.clientWidth + 1 &&
							one.clientWidth > 0 &&
							style.overflowX !== "visible"
						);
					}).length;
				const rect = header.getBoundingClientRect();
				return {
					box: { x: rect.x, y: rect.y, width: rect.width, height: rect.height },
					items,
					cutOff,
				};
			});
			expect(measured).not.toBeNull();
			if (measured === null) {
				continue;
			}
			expect(measured.box.x).toBeCloseTo(0, 0);
			expect(measured.box.width).toBeCloseTo(width, 0);
			expect(measured.box.height).toBeLessThanOrEqual(48.5);
			expect(measured.cutOff).toBe(0);
			expect(measured.items.length).toBeGreaterThan(0);
			const labels = measured.items.map((item) => item.label);
			if (width < 1024) {
				expect(labels).toContain("Menu");
			}
			expect(labels).toContain("udl");
			expect(labels.some((label) => label.startsWith("News about your access"))).toBe(true);
			expect(labels.some((label) => /^(No|\d+) notifications?$/.test(label))).toBe(true);
			const asked = labels.find((label) => /questions? waits? for an answer$/.test(label));
			const waits = Number(asked?.split(" ")[0] ?? "0");
			expect(waits).toBeGreaterThanOrEqual(2);
			expect(labels.some((label) => /for you to do$/.test(label))).toBe(true);
			expect(labels).toContain("Hello panel");
			expect(labels).toContain("Chat");
			for (const item of measured.items) {
				expect(item.fits, `cut off: ${item.label}`).toBe(true);
				const middle = item.box.y + item.box.height / 2;
				expect(Math.abs(middle - (measured.box.y + measured.box.height / 2))).toBeLessThanOrEqual(
					2,
				);
				expect(item.box.x).toBeGreaterThanOrEqual(measured.box.x - 0.5);
				expect(item.box.x + item.box.width).toBeLessThanOrEqual(
					measured.box.x + measured.box.width + 0.5,
				);
				expect(item.box.y).toBeGreaterThanOrEqual(measured.box.y - 0.5);
				expect(item.box.y + item.box.height).toBeLessThanOrEqual(
					measured.box.y + measured.box.height + 0.5,
				);
			}
			for (let one = 0; one < measured.items.length; one += 1) {
				for (let two = one + 1; two < measured.items.length; two += 1) {
					const a = measured.items[one]?.box;
					const b = measured.items[two]?.box;
					if (a === undefined || b === undefined) {
						continue;
					}
					const overlapX = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
					const overlapY = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
					expect(
						overlapX <= 0.5 || overlapY <= 0.5,
						`overlap between ${measured.items[one]?.label} and ${measured.items[two]?.label}`,
					).toBe(true);
				}
			}
			expect(
				await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
			).toBe(true);
		}
	} finally {
		await call(page, "close_question", {
			project: "udl",
			key: extra.key,
			outcome: "withdrawn",
		});
	}
});

/** The header's controls from the live dot on, left to right: each one's box, and the middle of
 * what is drawn in it. */
async function controls(
	page: Page,
): Promise<
	{ name: string; left: number; right: number; middle: number; icon: [number, number] }[]
> {
	return page.evaluate(() => {
		const roots: ParentNode[] = [...document.querySelectorAll("header.udl-header")];
		for (const root of roots) {
			for (const element of root.querySelectorAll("*")) {
				if (element.shadowRoot !== null) {
					roots.push(element.shadowRoot);
				}
			}
		}
		const all = roots
			.flatMap((root) => [...root.querySelectorAll("a, button, select, [data-testid=live-dot]")])
			.filter((element) => element.getBoundingClientRect().width > 0)
			.map((element) => {
				const box = element.getBoundingClientRect();
				const drawn = (
					element.querySelector("svg, .rounded-full") ?? element
				).getBoundingClientRect();
				return {
					name: element.getAttribute("aria-label") ?? element.getAttribute("title") ?? "",
					left: box.left,
					right: box.right,
					middle: box.top + box.height / 2,
					icon: [drawn.left + drawn.width / 2, drawn.top + drawn.height / 2] as [number, number],
				};
			})
			.sort((one, other) => one.left - other.left);
		return all.slice(all.findIndex((one) => one.name === "live"));
	});
}

test("the header's icons stand on one line, each in a box of one size, at one distance (45.43)", async ({
	page,
}) => {
	for (const width of WIDTHS) {
		await board(page, width, 844);
		const shown = await controls(page);
		const names = shown.map((one) => one.name);
		expect(names.length, `${width}: ${names.join(", ")}`).toBe(width < 1024 ? 7 : 9);

		const distances = shown.slice(1).map((one, index) => one.left - (shown[index]?.right ?? 0));
		for (const [index, distance] of distances.entries()) {
			expect(distance, `${width}: before ${names[index + 1]}`).toBeCloseTo(distances[0] ?? 0, 0);
		}
		const sizes = shown
			.filter((one) => one.name !== "Theme")
			.map((one) => Math.round(one.right - one.left));
		expect(new Set(sizes), `${width}: ${names.join(", ")}`).toEqual(
			new Set([width < 360 ? 28 : 32]),
		);
		for (const one of shown) {
			expect(one.middle, `${width}: ${one.name}`).toBeCloseTo(shown[0]?.middle ?? 0, 0);
			expect(one.icon[0], `${width}: ${one.name}`).toBeCloseTo((one.left + one.right) / 2, 0);
			expect(one.icon[1], `${width}: ${one.name}`).toBeCloseTo(one.middle, 0);
		}
		if (width < 1024) {
			const menu = await page.getByRole("button", { name: "Menu", exact: true }).boundingBox();
			expect((menu?.y ?? 0) + (menu?.height ?? 0) / 2).toBeCloseTo(shown[0]?.middle ?? 0, 0);
		}
		const shots = process.env.UDL_E2E_SHOTS?.trim();
		if (shots) {
			const theme = test.info().project.name;
			await page
				.locator("header.udl-header")
				.screenshot({ path: `${shots}/45.43-${width}-${theme}.png` });
		}
	}
});

test("the header stays at the top after scrolling a long page", async ({ page }) => {
	await board(page, 390, 844);
	await page.evaluate(() => {
		const spacer = document.createElement("div");
		spacer.style.height = "3000px";
		document.querySelector("main")?.append(spacer);
		window.scrollTo(0, document.body.scrollHeight);
	});
	await expect.poll(() => page.evaluate(() => window.scrollY)).toBeGreaterThan(100);
	const box = await page.locator("header.udl-header").boundingBox();
	expect(box).not.toBeNull();
	expect(box?.y).toBeCloseTo(0, 0);
});

test("from 1024 px on the menu begins where the header ends, with udl above it", async ({
	page,
}) => {
	for (const width of [1024, 1280, 1600]) {
		await board(page, width, 900);
		const headerBox = await page.locator("header.udl-header").boundingBox();
		const menuBox = await page.locator(".drawer-side").boundingBox();
		const brandBox = await page.getByRole("link", { name: "udl", exact: true }).boundingBox();
		expect(headerBox).not.toBeNull();
		expect(menuBox).not.toBeNull();
		expect(brandBox).not.toBeNull();
		if (headerBox === null || menuBox === null || brandBox === null) {
			continue;
		}
		expect(menuBox.y).toBeCloseTo(headerBox.y + headerBox.height, 0);
		expect(brandBox.x).toBeGreaterThanOrEqual(menuBox.x - 0.5);
		expect(brandBox.x + brandBox.width).toBeLessThanOrEqual(menuBox.x + menuBox.width + 0.5);
	}
});

test("a phone reads the header in order, opens the menu by keyboard, and finds theme and Sign out at its foot under the header", async ({
	page,
}) => {
	await board(page, 390, 844);
	await expect(
		page.locator("header.udl-header").getByRole("combobox", { name: "Theme" }),
	).toHaveCount(0);
	await expect(
		page.locator("header.udl-header").getByRole("button", { name: "Sign out" }),
	).toHaveCount(0);
	await page.getByRole("button", { name: "Menu" }).focus();
	await page.keyboard.press("Enter");
	await expect(page.locator("#nav")).toBeChecked();
	await expect(page.getByRole("combobox", { name: "Theme" })).toBeVisible();
	await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();
	const phoneColumnWidth = await page
		.locator(".drawer-side > div")
		.first()
		.evaluate((element) => element.getBoundingClientRect().width);
	const phoneEntries = await page.locator(".drawer-side ul.menu > li").evaluateAll((items) =>
		items.map((item) => {
			const link = item.querySelector("a, button") ?? item;
			return link.getBoundingClientRect().width;
		}),
	);
	expect(phoneEntries.length).toBeGreaterThan(8);
	for (const width of phoneEntries) {
		expect(Math.abs(width - (phoneColumnWidth - 16))).toBeLessThanOrEqual(2);
	}
	const headerBox = await page.locator("header.udl-header").boundingBox();
	const sideBox = await page.locator(".drawer-side").boundingBox();
	expect(headerBox).not.toBeNull();
	expect(sideBox).not.toBeNull();
	if (headerBox !== null && sideBox !== null) {
		expect(sideBox.y).toBeCloseTo(headerBox.y + headerBox.height, 0);
	}
	const themeBox = await page.getByRole("combobox", { name: "Theme" }).boundingBox();
	const signOutBox = await page.getByRole("button", { name: "Sign out" }).boundingBox();
	const menuBox = await page.locator(".drawer-side").boundingBox();
	expect(themeBox).not.toBeNull();
	expect(signOutBox).not.toBeNull();
	expect(menuBox).not.toBeNull();
	if (themeBox !== null && signOutBox !== null && menuBox !== null) {
		const menuBottom = menuBox.y + menuBox.height;
		expect(themeBox.y + themeBox.height).toBeGreaterThan(menuBottom - 120);
		expect(signOutBox.y + signOutBox.height).toBeGreaterThan(menuBottom - 120);
	}
	await page.keyboard.press("Enter");
	await expect(page.locator("#nav")).not.toBeChecked();
	await expect(page.locator(".drawer-overlay")).toBeHidden();

	await gotoWorkspace(page, "/ui/p/orch/board?project=udl");
	await expect(page.getByRole("button", { name: /notification/ })).toBeVisible();
	await page.locator("body").focus();
	const names: string[] = [];
	for (let step = 0; step < 8; step += 1) {
		await page.keyboard.press("Tab");
		names.push(await activeName(page));
	}
	expect(names).toEqual([
		"Skip to the page",
		"Menu",
		"udl",
		"News about your access, 2 unread",
		expect.stringMatching(/notification/),
		expect.stringMatching(/questions? wait(s)? for an answer|No questions wait/),
		expect.stringMatching(/for you to do$/),
		"Hello panel",
	]);
	await page.keyboard.press("Tab");
	expect(await activeName(page)).toBe("Chat");
	await page.keyboard.press("Shift+Tab");
	expect(await activeName(page)).toBe("Hello panel");
	await page.keyboard.press("Shift+Tab");
	expect(await activeName(page)).toMatch(/for you to do$/);
	await page.keyboard.press("Shift+Tab");
	expect(await activeName(page)).toMatch(/questions? wait(s)? for an answer|No questions wait/);
	await page.keyboard.press("Shift+Tab");
	expect(await activeName(page)).toMatch(/notification/);
});

test("every header part has its name and a tooltip, and the live dot keeps its word", async ({
	page,
}) => {
	await board(page, 1280, 900);
	const news = page.getByRole("button", { name: /^News about your access/ });
	await expect(news).toHaveAttribute("title", "News about your access, 2 unread");
	await expect(news).toHaveAttribute("aria-label", "News about your access, 2 unread");
	const chat = page.getByRole("button", { name: "Chat" });
	await expect(chat).toHaveAttribute("title", expect.stringContaining("Chat"));
	await expect(chat).toHaveAttribute("aria-label", "Chat");
	const hello = page.getByRole("button", { name: "Hello panel" });
	await expect(hello).toHaveAttribute("title", expect.stringContaining("Hello panel"));
	await expect(hello).toHaveAttribute("aria-label", "Hello panel");
	const bell = page.getByRole("button", { name: /notification/ });
	await expect(bell).toHaveAttribute("title", /notification/);
	await expect(bell).toHaveAttribute("aria-label", /notification/);
	const questions = page.getByRole("button", {
		name: /questions? wait(s)? for an answer|No questions wait/,
	});
	await expect(questions).toHaveAttribute("title", expect.stringMatching(/question/));
	await expect(questions).toHaveAttribute("aria-label", expect.stringMatching(/question/));
	const signOut = page.getByRole("button", { name: "Sign out" });
	await expect(signOut).toHaveAttribute("title", "Sign out");
	await expect(signOut).toHaveAttribute("aria-label", "Sign out");
	const dot = page.locator('[data-testid="live-dot"]');
	await expect(dot).toBeVisible();
	await expect(dot).toHaveAttribute("title", expect.stringContaining("live"));
	await expect(dot.getByText("live", { exact: true })).toHaveClass(/sr-only/);
	// (From 1024 px on theme and Sign out stand in the header, once, not in the menu.)
	await expect(
		page.locator("header.udl-header").getByRole("combobox", { name: "Theme" }),
	).toBeVisible();
	await expect(
		page.locator("header.udl-header").getByRole("button", { name: "Sign out" }),
	).toBeVisible();
	await expect(page.getByRole("combobox", { name: "Theme" })).toHaveCount(1);
	await expect(page.getByRole("button", { name: "Sign out" })).toHaveCount(1);
	// (The bell's slot lies on the header's own strip, not on a white box of its own.)
	const bellBackground = await bell.evaluate((element) => {
		const wrapper = element.closest(".udl-plugin");
		return wrapper === null ? "missing" : getComputedStyle(wrapper).backgroundColor;
	});
	expect(bellBackground).toBe("rgba(0, 0, 0, 0)");
});

test("a short window scrolls the menu in one column, every entry as wide as the menu, with the pencil last", async ({
	page,
}) => {
	await board(page, 1280, 600);
	const menu = page.locator(".drawer-side ul.menu");
	await expect(menu).toHaveCSS("flex-wrap", "nowrap");
	const columnWidth = await page
		.locator(".drawer-side > div")
		.first()
		.evaluate((element) => element.getBoundingClientRect().width);
	const metrics = await menu.evaluate((element) => {
		const list = element as HTMLElement;
		const entries = [...list.children].map((child) => {
			const box = child.getBoundingClientRect();
			const item = child.querySelector("a, button");
			const itemBox = item?.getBoundingClientRect() ?? box;
			return {
				x: itemBox.x,
				width: itemBox.width,
				label: item?.getAttribute("aria-label") ?? item?.textContent?.trim() ?? "",
			};
		});
		const last = list.lastElementChild;
		const lastLabel =
			last?.querySelector("button")?.getAttribute("aria-label") ?? last?.textContent?.trim() ?? "";
		return {
			width: list.clientWidth,
			scrolls: list.scrollHeight > list.clientHeight,
			entries,
			lastLabel,
		};
	});
	expect(metrics.entries.length).toBeGreaterThan(8);
	expect(metrics.scrolls).toBe(true);
	expect(metrics.lastLabel).toBe("Edit menu");
	const first = metrics.entries[0];
	expect(first).toBeDefined();
	if (first === undefined) {
		return;
	}
	for (const entry of metrics.entries) {
		expect(Math.abs(entry.x - first.x)).toBeLessThanOrEqual(1);
		expect(Math.abs(entry.width - (columnWidth - 16))).toBeLessThanOrEqual(2);
	}
});
