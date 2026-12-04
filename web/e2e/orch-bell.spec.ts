import { expect, type Page, test } from "@playwright/test";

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
	return page.getByRole("button", { name: /thing(s)? wait(s)? on you|Nothing waits on you/ });
}

/** What the bell says waits: 0 when it wears no badge. */
async function counted(page: Page): Promise<number> {
	const said = (await bell(page).getAttribute("aria-label")) ?? "";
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

test("the bell counts what waits, moves as a question is asked and answered, and links to it", async ({
	page,
}, testInfo) => {
	await page.goto("/ui/");
	await seeded(page);
	// (The bell is drawn before the inbox answers, and says 0 until it does: the expected count
	// is worked out from the response body, and the bell's own read is waited for with a poll
	// that can fail — the page's read and the bell's are two POSTs, so the poll is what waits.)
	const read = page.waitForResponse(
		(one) => one.url().includes("/plugins/orch/inbox") && one.request().method() === "POST",
		{ timeout: 30_000 },
	);
	await page.goto("/ui/p/orch/inbox");
	const said = (await (await read).json()) as {
		questions?: { state: string }[];
		actions?: { when: string }[];
		merge?: { ready?: unknown[] };
	};
	const open = (said.questions ?? []).filter((one) => one.state === "open").length;
	const due = (said.actions ?? []).filter((one) => one.when === "now").length;
	const ready = (said.merge?.ready ?? []).length;
	const settled = open + due + ready;
	await expect(bell(page)).toBeVisible();
	await expect.poll(async () => await counted(page), { timeout: 15_000 }).toBe(settled);

	const key = await ask(page, `Should the bell count this? ${testInfo.workerIndex}`);
	await expect.poll(async () => await counted(page), { timeout: 15_000 }).toBe(settled + 1);

	// (The dropdown groups by kind, and the question is a link to its own page.)
	await bell(page).click();
	const link = page.getByRole("link", { name: new RegExp(`^${key}`) }).first();
	await expect(link).toBeVisible();
	await expect(link).toHaveAttribute("href", `/ui/p/orch/questions/${key}`);

	// (And answering it takes the count down again, without a reload.)
	await call(page, "answer", { key, answer: "Yes" });
	await expect.poll(async () => await counted(page), { timeout: 15_000 }).toBe(settled);
});
