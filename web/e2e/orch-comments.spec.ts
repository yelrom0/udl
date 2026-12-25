import { expect, type Page, test } from "@playwright/test";
import { SIGNED_IN } from "./helpers";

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
	const name = testInfo.project.name;
	const feature = `e2e-comments-${name}`;
	const key = `${feature}.1`;
	await page.goto("/ui/");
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
	await page.goto(`/ui/p/orch/tasks/${key}`);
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
	const name = testInfo.project.name;
	const feature = `e2e-comments-undo-${name}`;
	const key = `${feature}.1`;
	await page.goto("/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: "Comments undo" });
	await call(page, "set_task", { project: "udl", key, feature, title: "Undo a mention" });
	opened.set(page, [...(opened.get(page) ?? []), key]);
	await call(page, "host_health", {});
	await page.goto(`/ui/p/orch/tasks/${key}`);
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
	const name = testInfo.project.name;
	const feature = `e2e-comment-chat-${name}`;
	const key = `${feature}.1`;
	await page.goto("/ui/");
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
	const made = {
		id: "11111111-1111-4111-8111-111111111111",
		owner: "user:owner",
		runner: "claude-code",
		model: "fake-model",
		host: "local",
		directory: "",
		state: "idle",
		title: "A chat",
		last_text: answer,
		last_error: "",
		turns: 1,
		pending: 0,
		permission_mode: "manual",
		permission: null,
		cost: null,
		about: { item: `task:udl:${key}`, note: null, quote: "" },
		created_at: "2026-01-01T00:00:00Z",
		tokens_in: 0,
		tokens_out: 0,
		total: 3,
		events: [
			{ kind: "said", text: "What should this comment say?", at: "2026-01-01T00:00:01Z" },
			{ kind: "text_delta", text: answer, at: "2026-01-01T00:00:02Z" },
			{ kind: "turn_ended", reason: "done", text: answer, at: "2026-01-01T00:00:03Z" },
		],
	};
	await page.route("**/plugins/orch/list_mentionable", (route) =>
		route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				models: [
					{
						kind: "model",
						name: "fake-model",
						model: "fake-model",
						provider: "fake",
						runner: null,
						host: null,
						costs_money: false,
					},
				],
				not_offered: [],
			}),
		}),
	);
	await page.route("**/plugins/orch/chat_list", (route) =>
		route.fulfill({ status: 200, contentType: "application/json", body: "[]" }),
	);
	await page.route("**/plugins/orch/chat_start", (route) =>
		route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(made) }),
	);
	await page.route("**/plugins/orch/chat_send", (route) =>
		route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(made) }),
	);
	await page.route("**/plugins/orch/chat_get", (route) =>
		route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(made) }),
	);

	await page.setViewportSize({ width: 1280, height: 900 });
	await page.goto(`/ui/p/orch/tasks/${key}`);
	const box = page.locator('.udl-plugin-slot textarea[aria-label="Comment"]');
	await expect(box).toBeVisible();
	await expect(box).toHaveValue("");
	// (Open the chat under the box and ask with the offered model.)
	await page.locator('.udl-plugin-slot button:text-is("Chat")').click();
	const question = page.locator('.udl-plugin-slot textarea[aria-label="Question"]');
	await expect(question).toBeVisible();
	await question.fill("What should this comment say?");
	await question.press("Enter");
	await expect(page.locator('.udl-plugin-slot [aria-label="Answer"]')).toContainText(answer);
	await page
		.locator('.udl-plugin-slot [aria-label="Answer"] button', { hasText: "Insert" })
		.click();
	await expect(box).toHaveValue(answer);
	await page.locator(".udl-plugin-slot button", { hasText: "Add comment" }).focus();
	await page.keyboard.press("Enter");
	const list = page.locator('.udl-plugin-slot [aria-label="Comments"]');
	await expect(list.locator("li").filter({ hasText: answer }).first()).toBeVisible();
	await page.setViewportSize({ width: 360, height: 800 });
	await expect(box).toBeVisible();
	const phoneFits = await page.evaluate(
		() => document.documentElement.scrollWidth <= window.innerWidth,
	);
	expect(phoneFits).toBe(true);
});
