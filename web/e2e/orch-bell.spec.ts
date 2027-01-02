import { expect, type Locator, type Page, test } from "@playwright/test";
import { gotoWorkspace, holdInbox, inbox } from "./helpers";

/**
 * The notification bell (29.16), in a real browser: it says how many things wait on a person, it
 * moves as a question is asked and answered without a reload, and its dropdown links to the
 * question's page. It asks on a task of its own (29.9), so it never answers another spec's
 * question — the e2e specs share one udl.
 */

/** A write from outside the page: the session's cookie, the CSRF header and the page's origin. */
async function call(page: Page, name: string, body: object): Promise<unknown> {
	const response = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(response.ok(), `${name} answered ${response.status()}: ${await response.text()}`).toBe(
		true,
	);
	return await response.json();
}

/** A project, a feature and a task of this spec's own. */
async function seeded(page: Page): Promise<void> {
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { key: "29", title: "The web UI" });
	await call(page, "set_task", { key: "29.9", feature: "29", title: "The bell" });
}

/** The bell, by what it says (its label is the count, so the same lookup finds it at any count;
 * the header point's own wrapper is `.udl-header-slot`, a page's plugin slots `.udl-plugin-slot`). */
function bell(page: Page) {
	return page.getByRole("button", { name: /^(\d+|No) notifications?$/ });
}

/** The questions icon beside it (45.28). */
function questions(page: Page) {
	return page.getByRole("button", { name: /questions? waits? for an answer$/ });
}

/** What an icon says waits: 0 when it wears no badge. */
async function counted(icon: Locator): Promise<number> {
	const said = (await icon.getAttribute("aria-label")) ?? "";
	const found = said.match(/^(\d+)/);
	return found === null ? 0 : Number.parseInt(found[1] ?? "0", 10);
}

async function ask(page: Page, title: string): Promise<string> {
	const found = (await call(page, "ask", {
		task: "29.9",
		title,
		text: "",
		options: [],
		blocking: false,
	})) as { key?: string };
	expect(found.key, "the question has a key").toBeTruthy();
	return found.key ?? "";
}

test("a question counts at its own icon and not at the bell, as it's asked and answered", async ({
	page,
}, testInfo) => {
	const held = await holdInbox(page);
	await gotoWorkspace(page, "/ui/");
	await seeded(page);
	// (The bell is drawn before the inbox answers, and says 0 until it does: the expected count
	// is worked out from the new page's own answer, and the bell's own read is waited for with a
	// poll that can fail — the page's read and the bell's are two POSTs, so the poll is what
	// waits.)
	await gotoWorkspace(page, "/ui/p/orch/inbox");
	// (The page's own read: the start page asks nothing of the inbox, 45.56.)
	await held.held;
	const said = await inbox(page);
	held.release();
	const open = (said.questions ?? []).filter((one) => one.state === "open").length;
	const ready = (said.merge?.ready ?? []).length;
	await expect(bell(page)).toBeVisible();
	await expect.poll(() => counted(questions(page)), { timeout: 15_000 }).toBe(open);
	await expect.poll(() => counted(bell(page)), { timeout: 15_000 }).toBe(ready);

	const key = await ask(page, `Should the bell count this? ${testInfo.workerIndex}`);
	await expect.poll(() => counted(questions(page)), { timeout: 15_000 }).toBe(open + 1);
	expect(await counted(bell(page))).toBe(ready);

	// (The question is a link to its own page.)
	await questions(page).click();
	const link = page.getByRole("link", { name: new RegExp(`^${key}`) }).first();
	await expect(link).toBeVisible();
	await expect(link).toHaveAttribute("href", `/ui/w/default/p/orch/questions/${key}?project=udl`);

	// (And answering it takes the count down again, without a reload.)
	await call(page, "answer", { key, answer: "Yes" });
	await expect.poll(() => counted(questions(page)), { timeout: 15_000 }).toBe(open);
});
