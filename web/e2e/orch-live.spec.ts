import { type Browser, expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN, unique } from "./helpers";

/**
 * 45.30: two browsers on one udl see each other's changes without a reload. One finishes a
 * to-do; the other's page loses it and the header's bell goes down by one.
 */

async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

const madeProjects: string[] = [];

test.afterEach(async ({ page }) => {
	for (const name of madeProjects.splice(0)) {
		try {
			await call(page, "delete_project", { name });
		} catch {
			// (The page may already be gone when a test failed before seeding.)
		}
	}
});

function toDos(page: Page) {
	return page.getByRole("button", { name: /^(\d+ things?|Nothing) for you to do$/ });
}

async function toDoCount(page: Page): Promise<number> {
	const label = (await toDos(page).getAttribute("aria-label")) ?? "";
	const found = label.match(/^(\d+)/);
	return found === null ? 0 : Number(found[1]);
}

async function openSecond(browser: Browser): Promise<{ page: Page; close: () => Promise<void> }> {
	const context = await browser.newContext({ storageState: SIGNED_IN });
	const page = await context.newPage();
	return { page, close: () => context.close() };
}

async function seeded(
	page: Page,
	testInfo: { project: { name: string } },
): Promise<{
	project: string;
	key: string;
}> {
	await gotoWorkspace(page, "/ui/");
	const project = unique(`live${testInfo.project.name}`);
	await call(page, "set_project", { name: project, title: `Live ${testInfo.project.name}` });
	madeProjects.push(project);
	const made = (await call(page, "set_action", {
		project,
		title: `Finish this (${testInfo.project.name})`,
		text: "A to-do both browsers see.",
		when: "now",
	})) as { key?: string };
	const key = made.key ?? "";
	expect(key, "the to-do has a key").toBeTruthy();
	return { project, key };
}

test("a to-do finished in one browser leaves the other's page and header without a reload", async ({
	page,
	browser,
}, testInfo) => {
	const { project, key } = await seeded(page, testInfo);
	const second = await openSecond(browser);
	try {
		await gotoWorkspace(page, `/ui/p/orch/actions?project=${project}`);
		await gotoWorkspace(second.page, `/ui/p/orch/actions?project=${project}`);
		await expect(page.locator(`#${key}`)).toBeVisible();
		await expect(second.page.locator(`#${key}`)).toBeVisible();

		const before = await toDoCount(second.page);
		expect(before).toBeGreaterThanOrEqual(1);

		const row = page.locator(`#${key}`);
		await row.getByLabel(`Result for ${key}`).fill("Done in the first browser");
		await row.getByRole("button", { name: "Done" }).click();
		await expect(page.locator(`#${key}`)).toHaveCount(0, { timeout: 15_000 });

		// (The other browser's page is not reloaded: its own row leaves and the header's number goes down.)
		await expect(second.page.locator(`#${key}`)).toHaveCount(0, { timeout: 15_000 });
		await expect.poll(() => toDoCount(second.page), { timeout: 15_000 }).toBe(before - 1);
	} finally {
		await second.close();
	}
});

test("after the second browser's connection is cut it catches up without a reload", async ({
	page,
	browser,
}, testInfo) => {
	const { project, key } = await seeded(page, testInfo);
	const second = await openSecond(browser);
	try {
		await gotoWorkspace(page, `/ui/p/orch/actions?project=${project}`);
		await gotoWorkspace(second.page, `/ui/p/orch/actions?project=${project}`);
		await expect(page.locator(`#${key}`)).toBeVisible();
		await expect(second.page.locator(`#${key}`)).toBeVisible();

		await second.page.context().setOffline(true);
		const row = page.locator(`#${key}`);
		await row.getByLabel(`Result for ${key}`).fill("Done while the other was offline");
		await row.getByRole("button", { name: "Done" }).click();
		await expect(page.locator(`#${key}`)).toHaveCount(0, { timeout: 15_000 });

		await second.page.context().setOffline(false);
		await expect(second.page.locator(`#${key}`)).toHaveCount(0, { timeout: 20_000 });
	} finally {
		await second.close();
	}
});

async function labelWith(page: Page, part: string): Promise<string> {
	const labels = await page
		.locator("header button[aria-haspopup='dialog']")
		.evaluateAll((buttons) => buttons.map((one) => one.getAttribute("aria-label") ?? ""));
	return labels.find((one) => one.includes(part)) ?? "";
}

function countOf(label: string): number {
	if (label.startsWith("Nothing") || label.startsWith("No ")) {
		return 0;
	}
	const found = /^(\d+)/.exec(label);
	return found === null ? 0 : Number(found[1]);
}

test("finishing a to-do and answering a question drop the header's numbers in another window (45.17)", async ({
	page,
}, testInfo) => {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: "45", title: "The web UI" });
	await call(page, "set_task", {
		project: "udl",
		key: "45.17",
		feature: "45",
		title: "The header",
	});

	const other = await page.context().newPage();
	await gotoWorkspace(other, "/ui/");

	const made = (await call(page, "set_action", {
		project: "udl",
		title: `Finish me in another window (${testInfo.project.name})`,
		text: "",
		when: "now",
	})) as { key?: string };
	const actionKey = made.key ?? "";
	expect(actionKey).toBeTruthy();
	const title = `Answer me in another window (${testInfo.project.name})`;
	const asked = (await call(page, "ask", {
		project: "udl",
		task: "45.17",
		title,
		text: "Pick one.",
		options: ["Yes"],
		blocking: false,
	})) as { key?: string };
	expect(asked.key).toBeTruthy();

	// (Each has its own icon and number, and the bell counts neither (45.42).)
	const toDosThere = async () => countOf((await toDos(other).getAttribute("aria-label")) ?? "");
	const questionsThere = async () => countOf(await labelWith(other, "question"));
	const bellThere = async () => countOf(await labelWith(other, "notification"));
	await expect.poll(toDosThere).toBeGreaterThanOrEqual(1);
	await expect.poll(questionsThere).toBeGreaterThanOrEqual(1);
	const toDosBefore = await toDosThere();
	const qaBefore = await questionsThere();
	const bellBefore = await bellThere();

	await gotoWorkspace(page, `/ui/p/orch/actions#${actionKey}`);
	const row = page.locator(`#${actionKey}`);
	await expect(row).toBeVisible();
	await row.getByLabel(`Result for ${actionKey}`).fill("Done in the other window");
	await row.getByRole("button", { name: "Done" }).click();
	// (It stays for a moment with its Undo (45.45), and goes by itself.)
	await expect(row.getByRole("button", { name: "Undo" })).toBeVisible();

	await expect.poll(toDosThere).toBe(toDosBefore - 1);
	expect(await questionsThere()).toBe(qaBefore);

	await gotoWorkspace(page, "/ui/p/orch/questions");
	const beingAsked = page.getByRole("region", { name: "Being asked" });
	const questionRow = beingAsked
		.locator("li")
		.filter({ has: page.getByRole("link", { name: title }) });
	await expect(questionRow).toBeVisible();
	await questionRow.getByRole("button", { name: "Yes" }).click();
	await expect(questionRow.getByRole("button", { name: "Undo" })).toBeVisible();
	// (It joins the answered ones once its moment with Undo is over.)
	await expect(
		page.getByRole("region", { name: "Answered" }).getByRole("link", { name: title }),
	).toBeVisible({ timeout: 15_000 });

	await expect.poll(questionsThere).toBe(qaBefore - 1);
	expect(await toDosThere()).toBe(toDosBefore - 1);
	expect(await bellThere()).toBe(bellBefore);
	await other.close();
});
