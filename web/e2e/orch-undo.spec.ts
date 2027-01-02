import { mkdirSync } from "node:fs";
import { expect, type Locator, type Page, type TestInfo, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.45's proof, in a real browser: an answer and a finished to-do are taken back with one click,
 * nothing that was said is lost, and a row that nobody touches goes by itself. Both themes run
 * against one udl, so each test makes its own task, question and to-do.
 */

/** A write from outside the page: the session's cookie, the CSRF header and the page's origin. */
async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: { project: "udl", ...body },
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

/** The key of what `made` made. */
const keyOf = (made: unknown): string => (made as { key: string }).key;

/** A task of this test's own, in the project both themes share. */
async function task(page: Page, testInfo: TestInfo, name: string): Promise<string> {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl", project: undefined });
	await call(page, "set_feature", { key: "45", title: "The web UI" });
	const key = `45.undo-${name}-${testInfo.project.name}`;
	await call(page, "set_task", { key, feature: "45", title: `Undo, ${name}` });
	return key;
}

/** A picture of the page at a computer's and a phone's width, when pictures are asked for. */
async function shoot(page: Page, testInfo: TestInfo, name: string): Promise<void> {
	const shots = process.env.UDL_E2E_SHOTS?.trim();
	if (!shots) {
		return;
	}
	mkdirSync(shots, { recursive: true });
	for (const width of [1280, 360]) {
		await page.setViewportSize({ width, height: 800 });
		await stillness(page);
		await page.screenshot({ path: `${shots}/45.45-${name}-${width}-${testInfo.project.name}.png` });
	}
	await page.setViewportSize({ width: 1280, height: 800 });
}

/** Wait until nothing slides any more: at a phone's width the menu leaves the page first. */
async function stillness(page: Page): Promise<void> {
	await page.evaluate(async () => {
		await new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)));
		await Promise.all(document.getAnimations().map((one) => one.finished.catch(() => {})));
	});
}

/** Whether nothing of `row` sticks out of the page at a phone's width. */
async function fitsAPhone(page: Page, row: Locator): Promise<void> {
	await page.setViewportSize({ width: 360, height: 800 });
	const box = await row.boundingBox();
	expect(box).not.toBeNull();
	expect((box?.x ?? 0) + (box?.width ?? 999)).toBeLessThanOrEqual(360);
	expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(
		true,
	);
	await page.setViewportSize({ width: 1280, height: 800 });
}

test("an answer is taken back with one click, and everything that was said stays (45.45)", async ({
	page,
}, testInfo) => {
	const about = await task(page, testInfo, "question");
	const key = keyOf(
		await call(page, "ask", {
			task: about,
			title: `Which repo does this go in? (${testInfo.project.name})`,
			options: ["The api one", "The web one"],
			blocking: true,
		}),
	);

	await gotoWorkspace(page, "/ui/p/orch/questions");
	const pinned = page
		.getByRole("region", { name: "Blocking" })
		.filter({ has: page.getByRole("link", { name: key, exact: true }) });
	await pinned.getByRole("button", { name: "The api one" }).click();

	const row = page.locator(`#${key}`);
	await expect(row).toContainText("Answered: The api one");
	await expect(pinned).toHaveCount(0);
	await fitsAPhone(page, row);
	await shoot(page, testInfo, "answered");

	await row.getByRole("button", { name: "Undo" }).click();
	await expect(row).toHaveCount(0);
	await expect(pinned.getByRole("button", { name: "The api one" })).toBeEnabled();

	// (udl has it open again, the task waits again, and nothing that was said is gone.)
	const found = (await call(page, "get_question", { key })) as {
		question: { state: string; answer: string | null };
		thread: { text: string }[];
	};
	expect(found.question).toMatchObject({ state: "open", answer: null });
	const correction =
		'Correction: the answer "The api one" was a mistake. This question is open again.';
	expect(found.thread.slice(-2).map((one) => one.text)).toEqual(["The api one", correction]);

	await pinned.getByRole("link", { name: "Open thread" }).click();
	const thread = page.getByRole("region", { name: "Thread" });
	await expect(thread).toContainText("The api one");
	await expect(thread).toContainText("was a mistake. This question is open again.");

	// (Answered on its own page, Undo stands beside the answer and doesn't run out.)
	await page.getByRole("button", { name: "The web one" }).click();
	const answer = page.getByRole("region", { name: "Answer", exact: true });
	await expect(answer).toContainText("The web one");
	await expect(answer.getByRole("button", { name: "Undo" })).toBeVisible();
	await shoot(page, testInfo, "thread");

	await gotoWorkspace(page, `/ui/p/orch/tasks/${about}`);
	const notes = page.getByRole("list", { name: "Comments" });
	await expect(notes.locator("li").filter({ hasText: `${key}, correction by` })).toHaveCount(1);
	await expect(notes.locator("li").filter({ hasText: `${key}, answered by` })).toHaveCount(2);
});

test("a finished to-do is opened again with what was typed (45.45)", async ({ page }, testInfo) => {
	const about = await task(page, testInfo, "to-do");
	const key = keyOf(
		await call(page, "set_action", { task: about, title: "Send the keys", when: "now" }),
	);

	await gotoWorkspace(page, "/ui/p/orch/actions");
	const row = page.locator(`#${key}`);
	await row.getByLabel(`Result for ${key}`).fill("Sent them.");
	await row.getByRole("button", { name: "Done" }).click();
	await expect(row.getByText("Finished")).toBeVisible();
	await expect(row.getByLabel(`Result for ${key}`)).toHaveCount(0);
	await fitsAPhone(page, row);
	await shoot(page, testInfo, "done");

	await row.getByRole("button", { name: "Undo" }).click();

	await expect(row.getByLabel(`Result for ${key}`)).toHaveValue("Sent them.");
	await gotoWorkspace(page, `/ui/p/orch/tasks/${about}`);
	await expect(page.getByRole("list", { name: "Comments" })).toContainText(
		`Correction: ${key} isn't done after all. Its result was: "Sent them."`,
	);
	await call(page, "drop_action", { key });
});

test("Done takes the card away at once, and the focus with the keyboard stays on the page (45.68)", async ({
	page,
}, testInfo) => {
	const about = await task(page, testInfo, "clear");
	const upper = keyOf(await call(page, "set_action", { task: about, title: "One", when: "now" }));
	const lower = keyOf(await call(page, "set_action", { task: about, title: "Two", when: "now" }));

	await gotoWorkspace(page, "/ui/p/orch/actions");
	for (const [key, byKeyboard] of [
		[upper, false],
		[lower, true],
	] as const) {
		const row = page.locator(`#${key}`);
		// (Without a result Done asks for one, and the cursor is where it goes.)
		await row.getByRole("button", { name: "Done" }).click();
		await expect(row.getByText("Write what came of it first.")).toBeVisible();
		await expect(row.getByLabel(`Result for ${key}`)).toBeFocused();
		await page.keyboard.type("It is in.");
		await row.getByRole("button", { name: "Done" }).click();
		await expect(row.getByText("Finished")).toBeVisible();

		const done = row.getByRole("button", { name: "Done" });
		if (byKeyboard) {
			await done.focus();
			await page.keyboard.press("Enter");
		} else {
			await shoot(page, testInfo, "clearing");
			await done.click();
		}
		// (Well before the ten seconds it would have stood there.)
		await expect(row).toHaveCount(0, { timeout: 3_000 });
		if (byKeyboard) {
			expect(await page.evaluate(() => document.activeElement?.tagName)).not.toBe("BODY");
		}
	}
});

test("a row that nobody touches goes by itself, and the rows below move up (45.45)", async ({
	page,
}, testInfo) => {
	const about = await task(page, testInfo, "time");
	const upper = keyOf(await call(page, "set_action", { task: about, title: "One", when: "now" }));
	const lower = keyOf(await call(page, "set_action", { task: about, title: "Two", when: "now" }));

	await gotoWorkspace(page, "/ui/p/orch/actions");
	const row = page.locator(`#${upper}`);
	const below = page.locator(`#${lower}`);
	await row.getByLabel(`Result for ${upper}`).fill("Done.");
	await row.getByRole("button", { name: "Done" }).click();
	await expect(row.getByRole("button", { name: "Undo" })).toBeVisible();
	const stood = (await below.boundingBox())?.y ?? 0;

	// (The pointer still lies where the button was, which is not reaching for it.)
	await expect(row).toHaveCount(0, { timeout: 15_000 });
	expect((await below.boundingBox())?.y ?? 0).toBeLessThan(stood);
	await call(page, "drop_action", { key: lower });
});

test("a row stays while the pointer is on it, and goes once it has left (45.45)", async ({
	page,
}, testInfo) => {
	const about = await task(page, testInfo, "reach");
	const key = keyOf(await call(page, "set_action", { task: about, title: "Reach", when: "now" }));
	// (A clock the test can turn on: a minute's wait without the minute.)
	await page.clock.install();

	await gotoWorkspace(page, "/ui/p/orch/actions");
	const row = page.locator(`#${key}`);
	await row.getByLabel(`Result for ${key}`).fill("Done.");
	await row.getByRole("button", { name: "Done" }).click();
	const undo = row.getByRole("button", { name: "Undo" });
	await undo.hover();
	await page.clock.runFor(60_000);
	await expect(undo).toBeVisible();
	await expect(row).not.toHaveAttribute("data-leaving");

	await page.mouse.move(2, 2);
	await page.clock.runFor(10_500);
	await expect(row).toHaveCount(0);
});

test("without motion the row keeps its colour and simply goes (45.45)", async ({
	page,
}, testInfo) => {
	await page.emulateMedia({ reducedMotion: "reduce" });
	const about = await task(page, testInfo, "still");
	const key = keyOf(await call(page, "set_action", { task: about, title: "Still", when: "now" }));

	await gotoWorkspace(page, "/ui/p/orch/actions");
	const row = page.locator(`#${key}`);
	await row.getByLabel(`Result for ${key}`).fill("Done.");
	await row.getByRole("button", { name: "Done" }).click();
	await expect(row.getByRole("button", { name: "Undo" })).toBeVisible();

	const styles = await row.evaluate((element) => {
		const lit = element.querySelector(".udl-lit");
		return {
			fades: getComputedStyle(element).transitionDuration,
			lights: lit === null ? null : getComputedStyle(lit).animationName,
		};
	});
	expect(styles).toEqual({ fades: "0s", lights: "none" });
});
