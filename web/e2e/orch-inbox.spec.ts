import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * The inbox in a real browser (29.3, 45.42): pulls ready to merge and answers, while a blocking
 * question and a to-do wait on pages of their own, one click away.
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

/**
 * The project, a feature and a task, and one blocking question with two options. Light and dark
 * run against one udl, so a retry finds the question its first try left open: that is the one to
 * answer.
 */
async function seeded(page: Page): Promise<void> {
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { key: "29", title: "The web UI" });
	await call(page, "set_task", { key: "29.3", feature: "29", title: "The inbox" });
	const asked = await page.request.post("/plugins/orch/ask", {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: {
			task: "29.3",
			title: "Should a task moved between agents keep its worktree?",
			text: "A task moved from one agent to another keeps its branch and its worktree.",
			options: ["Keep it", "Make a new one"],
			blocking: true,
		},
	});
	// (409: this task already waits on the question a retry asked.)
	expect([200, 201, 409]).toContain(asked.status());
}

/** The key of the one open blocking question. */
async function blockingKey(page: Page): Promise<string> {
	const inbox = (await call(page, "inbox", {})) as {
		questions?: { key: string; blocking: boolean }[];
	};
	const found = (inbox.questions ?? []).find((one) => one.blocking);
	expect(found, "a blocking question is open").toBeTruthy();
	return found?.key ?? "";
}

test("the inbox says when every model is out, and To action links the ask to its agent (44.2)", async ({
	page,
}) => {
	const until = "2026-12-24T08:00:00Z";
	// (The page reads the inbox of a project, so there is one, also when this test runs first.)
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await page.route("**/plugins/orch/inbox", async (route) => {
		await route.fulfill({
			status: 200,
			contentType: "application/json",
			body: JSON.stringify({
				project: "udl",
				who: "me",
				auto_merge: false,
				merger: null,
				merge: {
					project: "udl",
					auto_merge: false,
					merger: null,
					ready: [],
					coming: [],
					held: [],
					done: [],
				},
				questions: [],
				actions: [
					{
						key: "model-deepseek-a-one",
						title: "Choose another model for deepseek-a",
						text: "Every model deepseek-a may use is out.",
						when: "now",
						after: null,
						task: null,
						agent: "deepseek-a",
						assignee: "user:daniel",
					},
				],
				agents: [
					{
						name: "deepseek-a",
						title: "DeepSeek A",
						role: "implementer",
						state: "limited",
						task: null,
						line: "limited",
						current_model: "two",
						switched_from: "one",
						outages: [
							{ model: "one", until, why: "model not found", since: "2026-12-24T01:00:00Z" },
						],
						models_out_until: until,
					},
				],
				updated_at: new Date().toISOString(),
			}),
		});
	});
	await gotoWorkspace(page, "/ui/p/orch/inbox");

	const strip = page.getByRole("region", { name: "Agents" });
	await expect(strip).toContainText(`All models out until ${new Date(until).toLocaleString()}`);
	await expect(page.getByText("Choose another model for deepseek-a")).toHaveCount(0);
	await page.getByRole("link", { name: "to-dos", exact: true }).click();
	await expect(page).toHaveURL(/\/p\/orch\/actions/);
	await expect(page.getByRole("link", { name: /Choose another model/ })).toHaveAttribute(
		"href",
		"/ui/w/default/p/orch/agents/deepseek-a",
	);
});

test("the inbox leaves a blocking question to its page, where one click answers it (45.42)", async ({
	page,
}) => {
	// (The page is signed in by `auth.setup.ts`; it is loaded first so its own origin is known.)
	await gotoWorkspace(page, "/ui/");
	await seeded(page);
	const key = await blockingKey(page);
	await gotoWorkspace(page, "/ui/p/orch/inbox");
	await expect(page.getByRole("region", { name: "Ready to merge" })).toBeVisible();
	await expect(
		page.getByRole("button", { name: /^\d+ questions? waits? for an answer$/ }),
	).toBeVisible();
	await expect(page.getByRole("region", { name: "Blocking" })).toHaveCount(0);
	const shots = process.env.UDL_E2E_SHOTS?.trim();
	if (shots) {
		mkdirSync(shots, { recursive: true });
		const theme = test.info().project.name;
		for (const width of [1280, 360]) {
			await page.setViewportSize({ width, height: 800 });
			await page.screenshot({ path: `${shots}/45.42-inbox-${width}-${theme}.png` });
		}
		await page.setViewportSize({ width: 1280, height: 800 });
	}
	await page.getByRole("main").getByRole("link", { name: "Questions", exact: true }).click();
	await expect(page).toHaveURL(/\/p\/orch\/questions/);

	// (The plugin draws in its own shadow root; Playwright's locators see into it.)
	const pinned = page.getByRole("region", { name: "Blocking" });
	await expect(pinned).toBeVisible();
	await expect(
		pinned.getByRole("link", { name: "Should a task moved between agents keep its worktree?" }),
	).toBeVisible();
	// (Its task is a link to the task's own page.)
	await expect(pinned.getByRole("link", { name: "29.3" })).toHaveAttribute(
		"href",
		"/ui/w/default/p/orch/tasks/29.3",
	);

	await page.getByRole("button", { name: "Keep it" }).click();

	// (It leaves: nothing is pinned. The page reads again on the answer's event, so the empty
	// place is waited for, not read at once.)
	await expect(page.getByRole("region", { name: "Blocking" })).toHaveCount(0, { timeout: 15_000 });

	// (And udl has the answer, not just the page: the question is answered, with what was clicked.)
	// (`orch_get_question` answers the question, its thread, and what it names.)
	const found = (await call(page, "get_question", { key })) as {
		question?: { state?: string; answer?: string | null };
	};
	expect(found.question?.state).toBe("answered");
	expect(found.question?.answer).toBe("Keep it");
});
