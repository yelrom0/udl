import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 45.48's proof, in a real browser: the orchestrator's pages read udl's answers with Zod, under
 * the page rules udl serves them with. Those allow no generated code, which Zod's full package
 * tries for speed unless it is told not to, and the browser then says so.
 */

test.use({ storageState: SIGNED_IN });

/** One of the plugin's operations, through the API, the way a page calls it. */
async function call(page: Page, name: string, body: unknown): Promise<{ key?: string }> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return (await answer.json()) as { key?: string };
}

test("the orchestrator's pages draw what they read, and the console stays quiet", async ({
	page,
}, testInfo) => {
	// (Nine pages, each of them loaded whole.)
	test.slow();
	// (The project every spec shares: a feature's page opens only while udl has one, until 45.51.)
	const project = "udl";
	const feature = `read-${testInfo.project.name}`;
	const task = `${feature}.1`;
	const said: string[] = [];
	page.on("console", (message) => {
		if (message.type() === "error" || message.type() === "warning") {
			said.push(`${new URL(page.url()).pathname}: ${message.text()}`);
		}
	});
	page.on("pageerror", (error) => said.push(`${new URL(page.url()).pathname}: ${error.message}`));
	await page.addInitScript(() => {
		document.addEventListener("securitypolicyviolation", (event) => {
			console.error(`refused: ${event.violatedDirective} ${event.blockedURI}`);
		});
	});

	const response = await gotoWorkspace(page, "/ui/");
	const rules = (await response?.allHeaders())?.["content-security-policy"] ?? "";
	expect(rules).toContain("default-src 'self'");
	expect(rules).not.toContain("unsafe-eval");

	await call(page, "set_project", { name: project, title: "udl" });
	await call(page, "set_feature", { project, key: feature, title: "What is read", spec: "All." });
	await call(page, "set_task", { project, key: task, feature, title: "Read one task", size: "M" });
	await call(page, "add_note", {
		project,
		owner_kind: "task",
		owner: task,
		note_kind: "progress",
		text: "A note that was read.",
	});
	const question = await call(page, "ask", {
		project,
		task,
		title: "Is it read?",
		text: "Yes or no?",
	});
	const action = await call(page, "set_action", { project, title: "Read it aloud" });
	try {
		for (const [where, words] of [
			["board", "Read one task"],
			[`features/${feature}`, "What is read"],
			[`tasks/${task}`, "A note that was read."],
			["questions", "Is it read?"],
			["actions", "Read it aloud"],
			["inbox", "Inbox"],
			["progress", "Progress"],
			["agents", "Agents"],
			["merge", "Merge"],
		] as const) {
			await gotoWorkspace(page, `/ui/p/orch/${where}?project=${project}`);
			await expect(page.getByText(words).filter({ visible: true }).first()).toBeVisible();
		}
		expect(said).toEqual([]);

		// (And it would have been heard: code made from text, as Zod's full package tries it. From a
		// timer, because Chrome lets what a test runs directly past the page's rules.)
		await page.evaluate(() => {
			setTimeout(() => new Function(""));
		});
		await expect.poll(() => said.join("\n")).toContain("refused: script-src eval");
	} finally {
		// (What waits for a person is counted by other specs.)
		await call(page, "close_question", { project, key: question.key, outcome: "Read." });
		await call(page, "drop_action", { project, key: action.key });
	}
});
