import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 45.48's proof, in a real browser: the orchestrator's pages read udl's answers with Zod, under
 * the page rules udl serves them with. Those allow no generated code, which Zod's full package
 * tries for speed unless it is told not to, and the browser then says so.
 */

test.use({ storageState: SIGNED_IN });

/** One of the plugin's operations, through the API, the way a page calls it. */
async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

test("the orchestrator's pages draw what they read, and the console stays quiet", async ({
	page,
}, testInfo) => {
	// (Nine pages, each of them loaded whole.)
	test.slow();
	const project = `read-${testInfo.project.name}`;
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

	await call(page, "set_project", { name: project, title: "Reading" });
	try {
		await call(page, "set_feature", { project, key: "rd", title: "What is read", spec: "All." });
		await call(page, "set_task", {
			project,
			key: "rd.1",
			feature: "rd",
			title: "Read one task",
			size: "M",
		});
		await call(page, "add_note", {
			project,
			owner_kind: "task",
			owner: "rd.1",
			note_kind: "progress",
			text: "A note that was read.",
		});
		await call(page, "ask", { project, task: "rd.1", title: "Is it read?", text: "Yes or no?" });
		await call(page, "set_action", { project, title: "Read it aloud" });

		for (const [where, words] of [
			["board", "Read one task"],
			["features/rd", "What is read"],
			["tasks/rd.1", "A note that was read."],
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
		await call(page, "delete_project", { name: project });
	}
});
