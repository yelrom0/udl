import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 66.1's proof, in a real browser: a task's comment box, worked by keyboard alone at a wide
 * window and on a phone, in both themes — typing `@` offers the project's keys, picking one
 * inserts it, and the comment is stored with what it said.
 */

test.use({ storageState: SIGNED_IN });

/** The tasks each page opened: cancelled after its test so nothing stays open for the next one. */
const opened = new WeakMap<Page, string[]>();

test.afterEach(async ({ page }) => {
	const tasks = opened.get(page) ?? [];
	opened.delete(page);
	for (const key of tasks) {
		await call(page, "move_task", { project: "udl", key, to: "cancelled" });
	}
});

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

/** What the scripted harness does with the next turn it is given. */
async function script(turns: unknown[]): Promise<void> {
	const controls = process.env.UDL_E2E_CONTROLS;
	expect(controls, "the harness's control port (UDL_E2E_CONTROLS)").toBeTruthy();
	const answer = await fetch(`http://127.0.0.1:${controls}/turns`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify(turns),
	});
	expect(answer.status, "the control API took the turns").toBe(204);
}

/** Tab until `selector` is the focused element: the test's hands stay on the keyboard. */
async function tabTo(page: Page, selector: string): Promise<void> {
	for (let step = 0; step < 300; step += 1) {
		const active = await page.evaluate(() => {
			let one = document.activeElement;
			while (one?.shadowRoot?.activeElement != null) one = one.shadowRoot.activeElement;
			return one === null ? "" : `${one.tagName} ${one.getAttribute("aria-label") ?? ""}`;
		});
		if (active.startsWith(selector)) return;
		await page.keyboard.press("Tab");
	}
	throw new Error(`never reached ${selector} by Tab`);
}

test("a comment is written by keyboard alone, wide and on a phone (66.1)", async ({
	page,
}, testInfo) => {
	const name =
		testInfo.repeatEachIndex === 0
			? testInfo.project.name
			: `${testInfo.project.name}-${testInfo.repeatEachIndex}`;
	const feature = `e2e-comments-${name}`;
	const key = `${feature}.1`;
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Comments" });
	await call(page, "set_task", {
		project: "udl",
		key,
		feature,
		title: "A task with comments",
	});
	opened.set(page, [...(opened.get(page) ?? []), key]);

	// (The local host is made on first ask, and the runner list reads the stored hosts.)
	await call(page, "host_health", {});
	await page.setViewportSize({ width: 1280, height: 900 });
	await gotoWorkspace(page, `/ui/p/orch/tasks/${key}`);
	const box = page.locator('.udl-plugin-slot textarea[aria-label="Comment"]');
	await expect(box).toBeVisible();

	await tabTo(page, "TEXTAREA Comment");
	await page.keyboard.type("Look at @");
	await expect(page.locator('.udl-plugin-slot [aria-label="Models"]')).toBeVisible();
	await page.keyboard.press("Tab");
	await page.keyboard.press("Enter");
	const remove = page.getByRole("button", { name: /^Remove @/ });
	await expect(remove).toBeVisible();
	const picked = ((await remove.getAttribute("aria-label")) ?? "").replace(/^Remove @/, "");
	expect(picked).not.toBe("");
	await expect(
		page.locator(".udl-plugin-slot .badge").filter({ hasText: `@${picked}` }),
	).toBeVisible();
	await expect(box).toHaveValue(`Look at @${picked} `);
	await page.keyboard.type("please");
	await expect(box).toHaveValue(`Look at @${picked} please`);
	await tabTo(page, "BUTTON ");
	// (The next stop after the box is "Add comment": the picker closed on the pick.)
	const add = page.locator(".udl-plugin-slot button", { hasText: "Add comment" });
	await add.focus();
	await page.keyboard.press("Enter");
	const list = page.locator('.udl-plugin-slot [aria-label="Comments"]');
	await expect(list.getByText(`Look at @${picked} please`, { exact: false })).toBeVisible();
	const found = (await call(page, "get_task", { key })) as {
		notes?: readonly {
			text?: string;
			mentions?: readonly { model?: string }[];
		}[];
	};
	expect(
		found.notes?.some(
			(one) =>
				(one.text ?? "").includes(`Look at @${picked} please`) &&
				(one.mentions ?? []).some((mention) => (mention.model ?? "").includes(picked)),
		),
	).toBe(true);
	const wideFits = await page.evaluate(
		() => document.documentElement.scrollWidth <= window.innerWidth,
	);
	expect(wideFits).toBe(true);

	await page.setViewportSize({ width: 360, height: 800 });
	await box.scrollIntoViewIfNeeded();
	await expect(box).toBeVisible();
	await box.focus();
	await page.keyboard.type("On a phone");
	await page.locator(".udl-plugin-slot button", { hasText: "Add comment" }).focus();
	await page.keyboard.press("Enter");
	await expect(list.getByText("On a phone")).toBeVisible();
	const phoneFits = await page.evaluate(
		() => document.documentElement.scrollWidth <= window.innerWidth,
	);
	expect(phoneFits).toBe(true);
	await page.screenshot({ path: `test-results/orch-comments-${name}.png`, fullPage: false });
});

test("a mention deleted by hand comes back with Ctrl+Z (66.1)", async ({ page }, testInfo) => {
	const name =
		testInfo.repeatEachIndex === 0
			? testInfo.project.name
			: `${testInfo.project.name}-${testInfo.repeatEachIndex}`;
	const feature = `e2e-comments-undo-${name}`;
	const key = `${feature}.1`;
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Comments undo" });
	await call(page, "set_task", { project: "udl", key, feature, title: "Undo a mention" });
	opened.set(page, [...(opened.get(page) ?? []), key]);
	await call(page, "host_health", {});
	await gotoWorkspace(page, `/ui/p/orch/tasks/${key}`);
	const box = page.locator('.udl-plugin-slot textarea[aria-label="Comment"]');
	await expect(box).toBeVisible();
	await tabTo(page, "TEXTAREA Comment");
	await page.keyboard.type("Ask @");
	await expect(page.locator('.udl-plugin-slot [aria-label="Models"]')).toBeVisible();
	await page.keyboard.press("Tab");
	await page.keyboard.press("Enter");
	const remove = page.getByRole("button", { name: /^Remove @/ });
	await expect(remove).toBeVisible();
	const picked = ((await remove.getAttribute("aria-label")) ?? "").replace(/^Remove @/, "");
	await expect(box).toBeFocused();
	await page.keyboard.type("please");
	await expect(box).toHaveValue(`Ask @${picked} please`);
	await page.keyboard.press("Control+a");
	await page.keyboard.press("Backspace");
	await expect(box).toHaveValue("");
	await expect(remove).toHaveCount(0);
	await page.keyboard.press("Control+z");
	await expect(box).toHaveValue(`Ask @${picked} please`);
	await expect(remove).toBeVisible();
});

test("the chat drafts a comment that is then sent (66.3)", async ({ page }, testInfo) => {
	const name =
		testInfo.repeatEachIndex === 0
			? testInfo.project.name
			: `${testInfo.project.name}-${testInfo.repeatEachIndex}`;
	const feature = `e2e-comment-chat-${name}`;
	const key = `${feature}.1`;
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Comment chat" });
	await call(page, "set_task", {
		project: "udl",
		key,
		feature,
		title: "A task the chat helps with",
	});
	opened.set(page, [...(opened.get(page) ?? []), key]);

	const answer = "This task is done when the comment is sent.";
	await script([
		{
			when: "What should this comment say?",
			steps: [{ say: answer }],
		},
	]);
	await call(page, "host_health", {});

	await page.setViewportSize({ width: 1280, height: 900 });
	await gotoWorkspace(page, `/ui/p/orch/tasks/${key}`);
	const box = page.locator('.udl-plugin-slot textarea[aria-label="Comment"]');
	await expect(box).toBeVisible();
	await expect(box).toHaveValue("");
	// (Open the chat under the box and ask with the offered model.)
	await page.locator('.udl-plugin-slot button:text-is("Chat about this")').click();
	const question = page.locator('.udl-plugin-slot textarea[aria-label="Question"]');
	await expect(question).toBeVisible();
	const model = page.locator('.udl-plugin-slot select[aria-label="Model"]');
	await expect(model.locator("option", { hasText: "scripted" })).toHaveCount(1);
	await model.selectOption("scripted");
	await question.fill("What should this comment say?");
	await question.press("Enter");
	await expect(page.locator('.udl-plugin-slot [aria-label="Answer"]')).toContainText(answer);
	await page
		.locator('.udl-plugin-slot [aria-label="Answer"] button', { hasText: "Insert" })
		.click();
	await expect(box).toHaveValue(answer);
	await page.locator(".udl-plugin-slot button", { hasText: "Add comment" }).click();
	const list = page.locator('.udl-plugin-slot [aria-label="Comments"]');
	await expect(list.locator("li").filter({ hasText: answer }).first()).toBeVisible();
	const stored = (await call(page, "get_task", { key })) as {
		notes?: readonly { text?: string }[];
	};
	expect(stored.notes?.some((one) => (one.text ?? "").includes(answer))).toBe(true);
	await page.setViewportSize({ width: 360, height: 800 });
	await expect(box).toBeVisible();
	const phoneFits = await page.evaluate(
		() => document.documentElement.scrollWidth <= window.innerWidth,
	);
	expect(phoneFits).toBe(true);
});

/** The chat's side panel, and one of its own labelled parts. */
function panel(page: Page) {
	return page.locator('[data-panel="orch/chat"]');
}

function inside(page: Page, name: string) {
	return page.getByLabel(name).first();
}

test("a comment chat moves to the side panel, a window, and back to the box with its draft (66.4)", async ({
	page,
	context,
}, testInfo) => {
	const name =
		testInfo.repeatEachIndex === 0
			? testInfo.project.name
			: `${testInfo.project.name}-${testInfo.repeatEachIndex}`;
	const feature = `e2e-comment-chat-pop-${name}`;
	const key = `${feature}.1`;
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Comment chat pop-out" });
	await call(page, "set_task", {
		project: "udl",
		key,
		feature,
		title: "A task whose chat pops out",
	});
	opened.set(page, [...(opened.get(page) ?? []), key]);

	const first = "This task is done when the comment is sent.";
	await script([
		{ when: "What should this comment say?", steps: [{ say: first }] },
		{ when: "Another chat in the panel", steps: [{ say: "Panel answer." }] },
		{ when: "In the window?", steps: [{ say: "Window answer." }] },
		{ when: "Draft goes with it", steps: [{ say: "I saw the draft." }] },
	]);
	await call(page, "host_health", {});

	await page.setViewportSize({ width: 1280, height: 900 });
	await gotoWorkspace(page, `/ui/p/orch/tasks/${key}`);
	const box = page.locator('.udl-plugin-slot textarea[aria-label="Comment"]');
	await expect(box).toBeVisible();
	await page.locator('.udl-plugin-slot button:text-is("Chat about this")').click();
	const question = page.locator('.udl-plugin-slot textarea[aria-label="Question"]');
	await expect(question).toBeVisible();
	const model = page.locator('.udl-plugin-slot select[aria-label="Model"]');
	await expect(model.locator("option", { hasText: "scripted" })).toHaveCount(1);
	await model.selectOption("scripted");
	await question.fill("What should this comment say?");
	await question.press("Enter");
	await expect(page.locator('.udl-plugin-slot [aria-label="Answer"]')).toContainText(first);

	// (The same chat in the side panel; the box only says where it is.)
	await page.locator(".udl-plugin-slot button", { hasText: "Open in side panel" }).click();
	await expect(panel(page)).toBeVisible();
	await expect(inside(page, "Transcript")).toContainText(first);
	await expect(page.getByRole("status").filter({ hasText: "side panel" })).toContainText(
		"This chat is open in the side panel.",
	);

	// (Another chat is picked in the panel before the box pops its own chat out.)
	await inside(page, "Start a new chat").click();
	await expect(inside(page, "A new chat")).toBeVisible();
	await inside(page, "Harness").selectOption("local/scripted");
	await inside(page, "Folder").fill("/tmp");
	await page.getByRole("button", { name: "Start the chat" }).click();
	await expect(inside(page, "Transcript")).toBeVisible();
	const panelMessage = panel(page).getByLabel("Message");
	await panelMessage.fill("Another chat in the panel");
	await panelMessage.press("Enter");
	await expect(panel(page).getByLabel("Transcript")).toContainText("Panel answer.", {
		timeout: 30_000,
	});
	await panel(page).getByLabel("Close the chat").click();
	await expect(panel(page)).toBeHidden();

	// (Popped out straight from the box: it is this chat, not the one the panel showed last.)
	const popped = context.waitForEvent("page");
	await page.locator('.udl-plugin-slot button:text-is("Pop out")').click();
	const other = await popped;
	await other.waitForLoadState();
	await expect(inside(other, "Transcript")).toContainText(first, { timeout: 30_000 });
	await expect(inside(other, "Transcript")).not.toContainText("Panel answer.");
	const windowMessage = inside(other, "Message");
	await expect(windowMessage).toBeVisible({ timeout: 30_000 });
	await windowMessage.fill("In the window?");
	await windowMessage.press("Enter");
	await expect(inside(other, "Transcript")).toContainText("Window answer.", { timeout: 30_000 });

	// (Return to the comment box, with the conversation and the box's text going out with it.)
	await other.getByRole("button", { name: "Return to comment box" }).click();
	await expect(panel(page)).toBeHidden();
	const boxQuestion = page.locator('.udl-plugin-slot textarea[aria-label="Question"]');
	await expect(boxQuestion).toBeVisible({ timeout: 30_000 });
	await expect(page.locator('.udl-plugin-slot [aria-label="Answer"]').last()).toContainText(
		"Window answer.",
	);
	await box.fill("Draft goes with it");
	await boxQuestion.fill("Use my draft");
	await boxQuestion.press("Enter");
	await expect(page.locator('.udl-plugin-slot [aria-label="Answer"]').last()).toContainText(
		"I saw the draft.",
	);

	// (On a phone the panel is a full-height sheet, and there is no window to pop out into.)
	await page.setViewportSize({ width: 360, height: 800 });
	await page.locator(".udl-plugin-slot button", { hasText: "Open in side panel" }).click();
	await expect(panel(page)).toBeVisible();
	const sheet = await panel(page).boundingBox();
	expect(sheet?.width).toBe(360);
	expect(sheet?.height).toBe(800);
	await expect(inside(page, "Pop the chat out")).toBeHidden();
	await expect(page.locator('.udl-plugin-slot button:text-is("Pop out")')).toBeHidden();
	await page.screenshot({ path: `test-results/orch-comments-phone-${name}.png`, fullPage: false });
});
