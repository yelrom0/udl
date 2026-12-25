import { expect, type Page, test } from "@playwright/test";
import { SIGNED_IN } from "./helpers";

// 45.10: one header over the whole page, on one line at every width, above the menu from
// 1024 px on; theme and signing out in the header from 1024 px on and at the menu's foot on a
// phone; everything with a name and a tooltip.
test.use({ storageState: SIGNED_IN });

const WIDTHS = [320, 390, 768, 1024, 1280, 1600] as const;

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

async function prepare(page: Page): Promise<void> {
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
		route.fulfill({ json: { notices: [], unseen: 2 } }),
	);
	await page.goto("/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: "45", title: "The board as columns" });
	await call(page, "set_task", {
		project: "udl",
		key: "45.10",
		feature: "45",
		title: "One header over the whole page, on one line",
	});
	await call(page, "ask", {
		task: "45.10",
		title: "Which header?",
		text: "",
		options: [],
		blocking: false,
	});
}

async function board(page: Page, width: number, height: number): Promise<void> {
	await page.setViewportSize({ width, height });
	await page.goto("/ui/p/orch/board?project=udl");
	await expect(page.getByRole("button", { name: /wait(s)? on you/ })).toBeVisible();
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

test.beforeEach(async ({ page }) => {
	await prepare(page);
});

test("the header is one line over the whole page at every width, with nothing cut off or overlapping", async ({
	page,
}) => {
	for (const width of WIDTHS) {
		await board(page, width, 844);
		const header = page.locator("header.udl-header");
		const box = await header.boundingBox();
		expect(box).not.toBeNull();
		if (box === null) {
			continue;
		}
		expect(box.x).toBeCloseTo(0, 0);
		expect(box.width).toBeCloseTo(width, 0);
		expect(box.height).toBeLessThanOrEqual(48.5);

		const items = [
			page.getByRole("link", { name: "udl" }),
			page.getByRole("link", { name: /Changes/ }),
			page.getByRole("button", { name: /wait(s)? on you/ }),
			page.getByRole("button", { name: "Hello panel" }),
			page.getByRole("button", { name: "Chat" }),
		];
		if (width < 1024) {
			items.unshift(page.getByRole("button", { name: "Menu" }));
		}
		const boxes = [];
		for (const item of items) {
			await expect(item).toBeVisible();
			const itemBox = await item.boundingBox();
			expect(itemBox, `missing box for ${await item.getAttribute("aria-label")}`).not.toBeNull();
			if (itemBox === null) {
				continue;
			}
			const middle = itemBox.y + itemBox.height / 2;
			expect(Math.abs(middle - (box.y + box.height / 2))).toBeLessThanOrEqual(2);
			expect(itemBox.x).toBeGreaterThanOrEqual(box.x - 0.5);
			expect(itemBox.x + itemBox.width).toBeLessThanOrEqual(box.x + box.width + 0.5);
			expect(itemBox.y).toBeGreaterThanOrEqual(box.y - 0.5);
			expect(itemBox.y + itemBox.height).toBeLessThanOrEqual(box.y + box.height + 0.5);
			expect(
				await item.evaluate((element) => {
					const one = element as HTMLElement;
					return one.scrollWidth <= one.clientWidth + 1;
				}),
			).toBe(true);
			boxes.push({ itemBox, label: await item.getAttribute("aria-label") });
		}
		for (let one = 0; one < boxes.length; one += 1) {
			for (let two = one + 1; two < boxes.length; two += 1) {
				const a = boxes[one]?.itemBox;
				const b = boxes[two]?.itemBox;
				if (a === undefined || b === undefined) {
					continue;
				}
				const overlapX = Math.min(a.x + a.width, b.x + b.width) - Math.max(a.x, b.x);
				const overlapY = Math.min(a.y + a.height, b.y + b.height) - Math.max(a.y, b.y);
				expect(
					overlapX <= 0.5 || overlapY <= 0.5,
					`overlap between ${boxes[one]?.label} and ${boxes[two]?.label}`,
				).toBe(true);
			}
		}
		const cutOff = await header.evaluate(
			(element) =>
				[...element.querySelectorAll("*")].filter((node) => {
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
				}).length,
		);
		expect(cutOff).toBe(0);
		expect(
			await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),
		).toBe(true);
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
		const brandBox = await page.getByRole("link", { name: "udl" }).boundingBox();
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

	await page.goto("/ui/p/orch/board?project=udl");
	await expect(page.getByRole("button", { name: /wait(s)? on you/ })).toBeVisible();
	await page.locator("body").focus();
	const names: string[] = [];
	for (let step = 0; step < 6; step += 1) {
		await page.keyboard.press("Tab");
		names.push(await activeName(page));
	}
	expect(names).toEqual([
		"Skip to the page",
		"Menu",
		"udl",
		expect.stringContaining("Changes"),
		expect.stringMatching(/wait(s)? on you/),
		"Hello panel",
	]);
	await page.keyboard.press("Tab");
	expect(await activeName(page)).toBe("Chat");
	await page.keyboard.press("Shift+Tab");
	expect(await activeName(page)).toBe("Hello panel");
	await page.keyboard.press("Shift+Tab");
	expect(await activeName(page)).toMatch(/wait(s)? on you/);
});

test("every header part has its name and a tooltip, and the live dot keeps its word", async ({
	page,
}) => {
	await board(page, 1280, 900);
	const changes = page.getByRole("link", { name: /Changes/ });
	await expect(changes).toHaveAttribute("title", expect.stringContaining("Changes"));
	await expect(changes).toHaveAttribute("aria-label", expect.stringContaining("Changes"));
	const chat = page.getByRole("button", { name: "Chat" });
	await expect(chat).toHaveAttribute("title", expect.stringContaining("Chat"));
	await expect(chat).toHaveAttribute("aria-label", "Chat");
	const hello = page.getByRole("button", { name: "Hello panel" });
	await expect(hello).toHaveAttribute("title", expect.stringContaining("Hello panel"));
	await expect(hello).toHaveAttribute("aria-label", "Hello panel");
	const bell = page.getByRole("button", { name: /wait(s)? on you/ });
	await expect(bell).toHaveAttribute("title", expect.stringMatching(/wait(s)? on you/));
	await expect(bell).toHaveAttribute("aria-label", expect.stringMatching(/wait(s)? on you/));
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
