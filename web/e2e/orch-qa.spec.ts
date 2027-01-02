import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 29.7's proof, in a real browser: a question asked while the page is open arrives on the Q&A
 * page, answering it there says so and then leaves (45.45), and the decision is on the task — read through
 * `orch_get_task`'s notes, and then seen on 29.5's task page, which draws them.
 */

/** A write from outside the page: the session's cookie, the CSRF header and the page's origin. */
async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

/** The project, a feature and a task: what the question is about. */
async function seeded(page: Page): Promise<void> {
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { key: "29", title: "The web UI" });
	await call(page, "set_task", { key: "29.7", feature: "29", title: "Q&A" });
}

/** The question the test answers, asked with the API (as an agent or a person would). */
async function asked(page: Page): Promise<string> {
	const response = await page.request.post("/plugins/orch/ask", {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: {
			task: "29.7",
			title: "Should a question's answer be a note on the task?",
			text: "The decision belongs where the work is, so an agent that comes back to the task reads it.",
			options: ["A decision note", "Only on the question"],
			blocking: true,
		},
	});
	// (A retry finds the question its first try left open, and says so: either way there is one.)
	expect([200, 201, 409]).toContain(response.status());
	const found = response.ok() ? ((await response.json()) as { key?: string }) : null;
	return found?.key ?? "";
}

test("the Q&A page shows a question asked while it is open, answers it, and the decision is on the task (29.7)", async ({
	page,
}) => {
	await gotoWorkspace(page, "/ui/");
	await seeded(page);

	// (Asked while the page is open: 28.5's `orch.question.asked` is what makes it appear.)
	await gotoWorkspace(page, "/ui/p/orch/questions");
	await expect(page.getByRole("heading", { level: 1, name: "Q&A" })).toBeVisible();
	const key = await asked(page);

	const pinned = page.getByRole("region", { name: "Blocking" });
	await expect(pinned).toBeVisible();
	await expect(
		pinned.getByRole("link", { name: "Should a question's answer be a note on the task?" }),
	).toBeVisible();

	// (Answering it is one click: it isn't blocking any more at once, and its row says so.)
	await pinned.getByRole("button", { name: "A decision note" }).click();
	await expect(page.getByRole("region", { name: "Blocking" })).toHaveCount(0);

	// (Then it is in the answered card, with what was decided: the row for this question, since a
	// retry's earlier question is answered too and has the same shape.)
	const answered = page.getByRole("region", { name: "Answered" });
	const row = answered.locator("li").filter({ has: page.getByRole("link", { name: key }) });
	await expect(page.locator(`#${key}`)).toContainText("Answered: A decision note");
	await expect(row).toBeVisible({ timeout: 15_000 });
	await expect(row.getByText("A decision note")).toBeVisible();

	// (udl has the answer, not just the page.)
	const found = (await call(page, "get_question", { key })) as {
		question?: { state?: string; answer?: string | null };
	};
	expect(found.question?.state).toBe("answered");
	expect(found.question?.answer).toBe("A decision note");

	// (A question that offers no options is answered in the box: the same `orch_answer`, with
	// what was typed.)
	const openResponse = await page.request.post("/plugins/orch/ask", {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: {
			task: "29.7",
			title: "Which colour should a blocking card be?",
			text: "Say what it should be.",
			options: [],
			blocking: false,
		},
	});
	const open = (await openResponse.json()) as { key?: string };
	expect([200, 201]).toContain(openResponse.status());
	await gotoWorkspace(page, "/ui/p/orch/questions");
	const free = page.getByRole("region", { name: "Being asked" });
	const freeRow = free
		.locator("li")
		.filter({ has: page.getByRole("link", { name: open.key ?? "" }) });
	await freeRow.getByRole("link", { name: "Which colour should a blocking card be?" }).click();
	await page.getByRole("textbox", { name: "Answer" }).fill("the blue one");
	await page.getByRole("button", { name: "Answer", exact: true }).click();
	await expect(page.getByText("the blue one")).toBeVisible();

	// (And the decision is on the task, where an agent that comes back to it will read it: both
	// as udl answers it and on 29.5's task page, which draws the task's notes.)
	const task = (await call(page, "get_task", { key: "29.7" })) as {
		notes?: { note_kind: string; text: string; author: string }[];
	};
	// (Its own question's note: the note that names that question's key — the task may carry
	// other decisions, from other questions asked in it.)
	const decision = (task.notes ?? []).find(
		(one) => one.note_kind === "decision" && one.text.includes(key),
	);
	expect(decision, `a decision note for ${key} on the task`).toBeTruthy();
	expect(decision?.text).toContain("A decision note");

	await gotoWorkspace(page, "/ui/p/orch/tasks/29.7");
	const notes = page.getByRole("list", { name: "Comments" });
	// (Its own question's note, on the task's page as well: the list holds every note, and the
	// note names the question it answers.)
	const note = notes
		.locator("li")
		.filter({ hasText: `${key}, answered by` })
		.first();
	await expect(note).toBeVisible();
	expect(await note.textContent()).toContain("A decision note");
});

test("what one agent asks another is under All, apart from what waits for the reader (45.41, 45.55)", async ({
	page,
}) => {
	// (Only an agent's session asks another agent, so udl's answer is given one here.)
	await page.route("**/plugins/orch/list_questions*", async (route) => {
		const answer = await route.fetch();
		const body = (await answer.json()) as { questions: Record<string, unknown>[] };
		const between = {
			key: "Q-913",
			project: "udl",
			title: "trial's session failed: No session 'ses_1'.",
			text: "trial's session failed: No session 'ses_1'.",
			asked_by: "trial",
			to: "claude",
			for_me: false,
			returned: false,
			state: "open",
			task: "29.7",
			options: [],
			blocking: true,
			answer: null,
			answered_by: null,
			outcome: null,
			escalated: false,
		};
		await route.fulfill({ json: { ...body, questions: [...body.questions, between] } });
	});
	await gotoWorkspace(page, "/ui/");
	await seeded(page);

	for (const width of [1280, 360]) {
		await page.setViewportSize({ width, height: 900 });
		await gotoWorkspace(page, "/ui/p/orch/questions");
		await expect(page.getByText("0 open")).toBeVisible();
		const card = page.getByRole("region", { name: "Asked of others" });
		await expect(card).toHaveCount(0);
		await page.getByRole("button", { name: "All" }).click();
		await expect(card.getByText("trial waits for an answer from claude")).toBeVisible();
		await expect(page.getByRole("region", { name: "Blocking" })).toHaveCount(0);
		await expect(page.getByText("0 open")).toBeVisible();
		const isWider = await page.evaluate(
			() => document.documentElement.scrollWidth > window.innerWidth + 1,
		);
		expect(isWider).toBe(false);
		const shots = process.env.UDL_E2E_SHOTS?.trim();
		if (shots) {
			mkdirSync(shots, { recursive: true });
			const theme = test.info().project.name;
			await page.screenshot({ path: `${shots}/45.41-qa-${width}-${theme}.png` });
		}
	}
});
