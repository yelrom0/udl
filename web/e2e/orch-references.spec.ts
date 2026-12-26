import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.22's proof, in a real browser: a question that names a task links to it, and the task's
 * page links back to the question. A made-up key stays text.
 */

async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

test("a question's text links to the task it names, and the task links back (45.22)", async ({
	page,
}) => {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { key: "29", title: "The web UI" });
	await call(page, "set_task", {
		key: "29.22",
		feature: "29",
		title: "What a text names is a link",
	});
	const asked = await page.request.post("/plugins/orch/ask", {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: {
			task: "29.22",
			title: "Does a question link to its task?",
			text: "Follow 29.22 for the details, and 99.99 is made up.",
			options: [],
			blocking: false,
		},
	});
	expect([200, 201]).toContain(asked.status());
	const question = (await asked.json()) as { key?: string };
	expect(question.key).toBeTruthy();

	await gotoWorkspace(page, `/ui/p/orch/questions/${question.key ?? ""}`);
	await expect(page.getByRole("heading", { level: 1, name: "Q&A" })).toBeVisible();
	const link = page.locator(".udl-md").getByRole("link", { name: "29.22" });
	await expect(link).toBeVisible();
	await expect(page.getByText("99.99")).toBeVisible();
	await expect(page.getByRole("link", { name: "99.99" })).toHaveCount(0);

	// (Answering writes the decision note on the task, naming the question it answers.)
	await call(page, "answer", { key: question.key, project: "udl", answer: "Yes." });

	await link.click();
	await expect(page.getByRole("heading", { level: 1, name: "Task 29.22" })).toBeVisible();

	const back = page
		.getByRole("region", { name: "Comments" })
		.getByRole("link", { name: question.key ?? "" });
	await expect(back).toBeVisible();
	await back.click();
	await expect(page.getByRole("heading", { level: 1, name: "Q&A" })).toBeVisible();
	await expect(
		page.getByRole("heading", { name: "Does a question link to its task?" }),
	).toBeVisible();
});
