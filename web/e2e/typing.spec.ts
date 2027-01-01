import { type ConsoleMessage, expect, type Locator, type Page, test } from "@playwright/test";
import { acceptPasswordInvite, gotoWorkspace, SIGNED_IN, SIGNED_OUT, unique } from "./helpers";

/**
 * 45.47: a person types with Vim's or Emacs' keys in udl's text boxes. In a real browser and both
 * themes, since the editor needs a real selection, and udl's own page rules must let it draw.
 */

type Mode = "normal" | "vim" | "emacs";

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

/** Keep the mode as the account page does. */
async function typeLike(page: Page, mode: Mode): Promise<void> {
	const headers = { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin };
	const path = "/session/preferences/typing";
	const answer =
		mode === "normal"
			? await page.request.delete(path, { headers })
			: await page.request.put(path, { headers, data: { value: { mode } } });
	expect(answer.ok(), await answer.text()).toBe(true);
}

/** A task of this test's own, its page open, and what the browser refused on it. */
async function openTask(page: Page, mode: Mode, refused: string[]): Promise<string> {
	const feature = unique("e2e-typing");
	const key = `${feature}.1`;
	const heard = (message: ConsoleMessage): void => {
		if (/Content Security Policy|Refused to/i.test(message.text())) {
			refused.push(message.text());
		}
	};
	page.on("console", heard);
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Typing" });
	await call(page, "set_task", { project: "udl", key, feature, title: "A task to write on" });
	await call(page, "host_health", {});
	await typeLike(page, mode);
	await gotoWorkspace(page, `/ui/p/orch/tasks/${key}`);
	return key;
}

async function notesOf(page: Page, key: string): Promise<string[]> {
	const found = (await call(page, "get_task", { key })) as { notes?: { text?: string }[] };
	return (found.notes ?? []).map((one) => one.text ?? "");
}

/** The comment box's own text, where the keys go. */
const comment = (page: Page): Locator =>
	page.locator('.udl-plugin-slot [data-textbox] .cm-content[aria-label="Comment"]');

const text = (box: Locator): Promise<string> =>
	box.evaluate((node) =>
		[...node.querySelectorAll(".cm-line")].map((line) => line.textContent ?? "").join("\n"),
	);

const fits = (page: Page): Promise<boolean> =>
	page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth);

test.describe("on a task", () => {
	test.use({ storageState: SIGNED_IN });

	let key = "";
	let refused: string[] = [];

	test.beforeEach(() => {
		refused = [];
	});

	test.afterEach(async ({ page }) => {
		await typeLike(page, "normal");
		await call(page, "move_task", { project: "udl", key, to: "cancelled" });
	});

	test("a comment is written, changed, undone and sent with Vim's keys", async ({
		page,
	}, testInfo) => {
		key = await openTask(page, "vim", refused);
		const box = comment(page);
		await box.click();
		const panel = page.locator(".udl-plugin-slot [data-textbox] .cm-vim-panel").last();
		await expect(panel).toContainText("INSERT");

		await page.keyboard.type("one two three");
		await page.keyboard.press("Shift+Enter");
		await page.keyboard.type("and four");
		expect(await text(box)).toBe("one two three\nand four");

		await page.keyboard.press("Escape");
		await expect(panel).toContainText("NORMAL");
		await page.keyboard.type("ggwciw2");
		await page.keyboard.press("Escape");
		expect(await text(box)).toBe("one 2 three\nand four");
		await page.keyboard.type("u");
		expect(await text(box)).toBe("one two three\nand four");

		await page.keyboard.type("/four");
		await page.keyboard.press("Enter");
		await page.keyboard.type("x");
		expect(await text(box)).toBe("one two three\nand our");
		// (The letter under the block caret can be read: it isn't drawn in the caret's own colour.)
		const caret = await page
			.locator(".udl-plugin-slot [data-textbox] .cm-fat-cursor")
			.first()
			.evaluate((node) => {
				const style = getComputedStyle(node);
				return [
					style.backgroundColor,
					style.getPropertyValue("-webkit-text-fill-color"),
					style.color,
				];
			});
		expect(caret[0]).toBe(caret[2]);
		expect(caret[1]).not.toBe(caret[0]);
		await page.locator(".udl-plugin-slot [data-textbox]").last().scrollIntoViewIfNeeded();
		await page.screenshot({ path: testInfo.outputPath("vim.png") });

		await page.keyboard.type(":w");
		await page.keyboard.press("Enter");
		const list = page.locator('.udl-plugin-slot [aria-label="Comments"]');
		await expect(list.getByText("one two three", { exact: false })).toBeVisible();
		expect(await notesOf(page, key)).toContain("one two three\nand our");
		await expect(box).toHaveText(/^Write a comment/);
		expect(await fits(page)).toBe(true);
		expect(refused).toEqual([]);
	});

	test("a line is cut, pasted and sent with Emacs' keys", async ({ page }, testInfo) => {
		key = await openTask(page, "emacs", refused);
		const box = comment(page);
		await box.click();
		await page.keyboard.type("one two three");
		await page.keyboard.press("Control+a");
		await page.keyboard.press("Control+k");
		await expect(box).toHaveText(/^Write a comment/);
		await page.keyboard.press("Control+y");
		await page.keyboard.press("Control+y");
		expect(await text(box)).toBe("one two threeone two three");
		await page.screenshot({ path: testInfo.outputPath("emacs.png") });
		await page.keyboard.press("Control+x");
		await page.keyboard.press("Control+s");
		const list = page.locator('.udl-plugin-slot [aria-label="Comments"]');
		await expect(list.getByText("one two threeone two three")).toBeVisible();
		expect(await fits(page)).toBe(true);
		expect(refused).toEqual([]);
	});

	for (const mode of ["vim", "emacs"] as const) {
		test(`@ offers and completes, and Tab leaves the box, with ${mode}`, async ({ page }) => {
			key = await openTask(page, mode, refused);
			const box = comment(page);
			await box.click();
			await page.keyboard.type("Look at @");
			const models = page.locator('.udl-plugin-slot [aria-label="Models"]');
			await expect(models).toBeVisible();
			await models.getByRole("button").first().click();
			const remove = page.getByRole("button", { name: /^Remove @/ });
			const picked = ((await remove.getAttribute("aria-label")) ?? "").replace(/^Remove @/, "");
			expect(picked).not.toBe("");
			// (The caret is where the name ends, and the box has the focus again.)
			await page.keyboard.type("please");
			expect(await text(box)).toBe(`Look at @${picked} please`);

			await page.keyboard.press("Tab");
			const inside = await page.evaluate(() => {
				let one = document.activeElement;
				while (one?.shadowRoot?.activeElement != null) one = one.shadowRoot.activeElement;
				return one?.classList.contains("cm-content") ?? false;
			});
			expect(inside).toBe(false);
			expect(await text(box)).toBe(`Look at @${picked} please`);
			expect(refused).toEqual([]);
		});
	}

	test("the editor isn't loaded in Normal, and isn't used without a keyboard", async ({
		page,
		browser,
	}) => {
		const loaded: string[] = [];
		page.on("request", (request) => {
			if (/\/editor-[^/]*\.js/.test(request.url())) {
				loaded.push(request.url());
			}
		});
		key = await openTask(page, "normal", refused);
		const plain = page.locator('.udl-plugin-slot textarea[aria-label="Comment"]');
		await plain.fill("plain");
		await expect(plain).toHaveValue("plain");
		expect(loaded).toEqual([]);

		await typeLike(page, "vim");
		const phone = await browser.newContext({
			storageState: SIGNED_IN,
			viewport: { width: 360, height: 800 },
			isMobile: true,
			hasTouch: true,
		});
		try {
			const small = await phone.newPage();
			await gotoWorkspace(small, new URL(page.url()).href);
			await expect(small.locator('textarea[aria-label="Comment"]')).toBeVisible();
			await expect(small.locator("html")).toHaveAttribute("data-typing", "vim");
			await expect(small.locator("[data-textbox]")).toHaveCount(0);
		} finally {
			await phone.close();
		}
	});
});

test.describe("on the account page", () => {
	test.use({ storageState: SIGNED_OUT });

	test("a person chooses a mode, and another open tab follows at once", async ({
		page,
		context,
	}, testInfo) => {
		await acceptPasswordInvite(page, unique("typing"), "correct horse battery");
		const other = await context.newPage();
		await gotoWorkspace(other, page.url());
		const select = page.getByLabel("Typing mode");
		await expect(select).toHaveValue("normal");
		await expect(other.getByLabel("Typing mode")).toHaveValue("normal");

		await select.selectOption("vim");
		await expect(other.getByLabel("Typing mode")).toHaveValue("vim");
		await expect(other.locator("html")).toHaveAttribute("data-typing", "vim");
		await page.reload();
		await expect(select).toHaveValue("vim");

		await page.setViewportSize({ width: 360, height: 800 });
		await select.selectOption("emacs");
		await expect(page.getByText(/Ctrl\+W/)).toBeVisible();
		await select.scrollIntoViewIfNeeded();
		await page.screenshot({ path: testInfo.outputPath("account.png") });
		expect(await fits(page)).toBe(true);
	});
});
