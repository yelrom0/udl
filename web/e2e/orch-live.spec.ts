import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.17's live count: finishing a to-do and answering a question in one window moves the bell's
 * and the Q&A icon's numbers down in another window without a reload (they publish
 * `orch.action.finished`, `orch.action.dropped` and `orch.question.closed`, and the header reads
 * again on them).
 */

async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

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
	await call(page, "set_feature", { key: "45", title: "The web UI" });
	await call(page, "set_task", { key: "45.17", feature: "45", title: "The header" });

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
		task: "45.17",
		title,
		text: "Pick one.",
		options: ["Yes"],
		blocking: false,
	})) as { key?: string };
	expect(asked.key).toBeTruthy();

	await expect.poll(async () => countOf(await labelWith(other, "wait"))).toBeGreaterThanOrEqual(2);
	const bellBefore = countOf(await labelWith(other, "wait"));
	const qaBefore = countOf(await labelWith(other, "question"));
	expect(qaBefore).toBeGreaterThanOrEqual(1);

	await gotoWorkspace(page, `/ui/p/orch/actions#${actionKey}`);
	const row = page.locator(`#${actionKey}`);
	await expect(row).toBeVisible();
	await row.getByLabel(`Result for ${actionKey}`).fill("Done in the other window");
	await row.getByRole("button", { name: "Done" }).click();
	await expect(page.locator(`#${actionKey}`)).toHaveCount(0);

	await expect.poll(async () => countOf(await labelWith(other, "wait"))).toBe(bellBefore - 1);
	expect(countOf(await labelWith(other, "question"))).toBe(qaBefore);

	await gotoWorkspace(page, "/ui/p/orch/questions");
	const beingAsked = page.getByRole("region", { name: "Being asked" });
	const questionRow = beingAsked
		.locator("li")
		.filter({ has: page.getByRole("link", { name: title }) });
	await expect(questionRow).toBeVisible();
	await questionRow.getByRole("button", { name: "Yes" }).click();
	await expect(beingAsked.getByRole("link", { name: title })).toHaveCount(0);
	await expect(
		page.getByRole("region", { name: "Answered" }).getByRole("link", { name: title }),
	).toBeVisible();

	await expect.poll(async () => countOf(await labelWith(other, "question"))).toBe(qaBefore - 1);
	await expect.poll(async () => countOf(await labelWith(other, "wait"))).toBe(bellBefore - 2);
	await other.close();
});
