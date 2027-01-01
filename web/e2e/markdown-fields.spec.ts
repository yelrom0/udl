import { mkdirSync } from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.31's proof in a real browser: one text with every kind of formatting is drawn as markdown
 * on every orchestrator page that shows a markdown field and on a generated page; unsafe text
 * stays text on the shell's page and the generated page; a list preview is cut by the browser
 * at three lines, so its dots appear only when something is cut; and the same long to-do is
 * pictured on the To action page, on its task and in a generated page, in both
 * themes at a computer and a phone width.
 */

const SHOTS = process.env.UDL_E2E_SHOTS ?? "/tmp/opencode";

async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

const TEXT = [
	"## Heading",
	"",
	"A paragraph with **bold**, *italic*, `inline` and a [link](https://example.com/x).",
	"",
	"```sh",
	"$ echo hi",
	"```",
	"",
	"| Column | Value |",
	"| --- | --- |",
	"| one | 1 |",
	"",
	"- one",
	"- [x] done",
	"",
	"> quoted",
].join("\n");

const UNSAFE = [
	'<script>alert(1)</script><img src="x" onerror="alert(2)"><p style="color:red">hi</p>',
	"",
	"**safe bold**",
].join("\n");

function projectName(_testInfo: { readonly project: { readonly name: string } }): string {
	// (The one project other specs use, so a spec that ran before leaves no second project.)
	return "udl";
}

async function seed(page: Page, project: string, description = TEXT): Promise<void> {
	await call(page, "delete_project", { name: project });
	await call(page, "set_project", {
		name: project,
		title: "Markdown fields",
		description,
		rules: description,
	});
	await call(page, "set_feature", {
		project,
		key: "md",
		title: "Every formatting kind",
		spec: TEXT,
	});
	await call(page, "set_task", {
		project,
		key: "md.1",
		feature: "md",
		title: "A task with the long text",
		spec: TEXT,
	});
	await call(page, "add_note", {
		owner_kind: "feature",
		owner: "md",
		project,
		text: TEXT,
	});
	await call(page, "add_note", {
		owner_kind: "task",
		owner: "md.1",
		project,
		text: TEXT,
	});
	const asked = (await call(page, "ask", {
		project,
		task: "md.1",
		title: "A question with the long text",
		text: TEXT,
		options: ["Yes"],
	})) as { key?: string };
	const question = asked.key ?? "";
	await call(page, "answer", { project, key: question, answer: TEXT });
	await call(page, "reply", { project, key: question, text: TEXT });
	const closed = (await call(page, "ask", {
		project,
		task: "md.1",
		title: "A closed question with the long text",
		text: TEXT,
	})) as { key?: string };
	await call(page, "close_question", { project, key: closed.key ?? "", outcome: TEXT });
	await call(page, "set_agent", {
		name: `agent-${project}`,
		title: "Markdown agent",
		runner: "claude-code",
		role: "implementer",
		brief: TEXT,
	});
	await call(page, "set_action", {
		project,
		title: "Long to-do",
		text: TEXT,
		when: "now",
		task: "md.1",
	});
	await call(page, "add_note", {
		owner_kind: "action",
		owner: "A-1",
		project,
		text: TEXT,
	});
}

async function clean(page: Page, project: string): Promise<void> {
	try {
		await call(page, "delete_agent", { name: `agent-${project}` });
	} catch {
		// (It may not have been made when a test failed early.)
	}
	try {
		await call(page, "delete_project", { name: project });
	} catch {
		// (The page may already be gone when a test failed before seeding.)
	}
}

/** Every `.udl-md` in `scope` has no raw markdown markers left on screen. */
async function expectNoRawMarkers(scope: Page | Locator): Promise<void> {
	const roots = scope.locator(".udl-md");
	await expect(roots.first()).toBeVisible();
	await expect
		.poll(async () => {
			const texts = await roots.allTextContents();
			return texts.filter(
				(text) =>
					text.includes("**") ||
					text.includes("`") ||
					text.includes("| --- |") ||
					text.includes("[link]("),
			);
		})
		.toEqual([]);
}

/** The rendered markdown has every element TEXT asks for. */
async function expectEveryElement(root: Locator): Promise<void> {
	await expect(root.locator("h2", { hasText: "Heading" }).first()).toBeVisible();
	expect(await root.locator("strong", { hasText: "bold" }).count()).toBeGreaterThan(0);
	expect(await root.locator("em", { hasText: "italic" }).count()).toBeGreaterThan(0);
	expect(await root.locator("pre", { hasText: "echo hi" }).count()).toBeGreaterThan(0);
	expect(await root.locator("table").count()).toBeGreaterThan(0);
	expect(await root.locator("blockquote", { hasText: "quoted" }).count()).toBeGreaterThan(0);
	expect(await root.locator("a[href='https://example.com/x']").count()).toBeGreaterThan(0);
}

/** A list or table cell's three-line preview: prose and inline formatting, without tables or code. */
async function expectPreview(root: Locator): Promise<void> {
	await expect(root.locator("h2", { hasText: "Heading" }).first()).toBeVisible();
	expect(await root.locator("strong", { hasText: "bold" }).count()).toBeGreaterThan(0);
	expect(await root.locator("em", { hasText: "italic" }).count()).toBeGreaterThan(0);
	expect(await root.locator("code", { hasText: "inline" }).count()).toBeGreaterThan(0);
	expect(await root.locator("blockquote", { hasText: "quoted" }).count()).toBeGreaterThan(0);
	expect(await root.locator("a[href='https://example.com/x']").count()).toBeGreaterThan(0);
	expect(await root.locator("table").count()).toBe(0);
	expect(await root.locator("pre").count()).toBe(0);
}

async function screenshot(
	page: Page,
	testInfo: { readonly project: { readonly name: string } },
	name: string,
): Promise<void> {
	mkdirSync(SHOTS, { recursive: true });
	await page.screenshot({
		path: `${SHOTS}/45.31-${testInfo.project.name}-${name}.png`,
		fullPage: true,
	});
}

test.describe("markdown fields (45.31)", () => {
	test("a short preview is whole and a long one is cut at three lines by the browser", async ({
		page,
	}, testInfo) => {
		const project = projectName(testInfo);
		try {
			await gotoWorkspace(page, "/ui/");
			await call(page, "delete_project", { name: project });
			await call(page, "set_project", { name: project, title: "Line clamp" });
			await call(page, "set_feature", { project, key: "md", title: "Line clamp" });
			// (A task waits on one question at a time, so each has its own.)
			for (const [index, text] of ["A short text that fits on one line.", TEXT].entries()) {
				const task = `md.${index + 1}`;
				await call(page, "set_task", { project, key: task, feature: "md", title: "A task" });
				await call(page, "ask", {
					project,
					task,
					title: "Which one?",
					text,
					options: [],
					blocking: true,
				});
			}
			await gotoWorkspace(page, `/ui/p/orch/questions?project=${project}`);
			const pinned = page.getByRole("region", { name: "Blocking" });
			const short = pinned.locator(".udl-md").filter({ hasText: "A short text that fits" });
			const long = pinned.locator(".udl-md").filter({ hasText: "Heading" });
			await expect(short).toBeVisible();
			await expect(long).toBeVisible();
			await expect(long.locator("strong", { hasText: "bold" })).toHaveCount(1);

			const measure = async (root: Locator) =>
				await root.evaluate((element) => {
					const style = getComputedStyle(element);
					const after = getComputedStyle(element, "::after");
					return {
						clamp: style.getPropertyValue("-webkit-line-clamp").trim(),
						display: style.display,
						overflow: style.overflow,
						after: after.content,
						clientHeight: element.clientHeight,
						scrollHeight: element.scrollHeight,
					};
				});
			const shortBox = await measure(short);
			expect(shortBox.clamp).toBe("3");
			expect(shortBox.overflow).toBe("hidden");
			expect(shortBox.after).not.toContain("…");
			expect(shortBox.scrollHeight).toBeLessThanOrEqual(shortBox.clientHeight + 1);

			const longBox = await measure(long);
			expect(longBox.clamp).toBe("3");
			expect(longBox.overflow).toBe("hidden");
			expect(longBox.after).not.toContain("…");
			expect(longBox.display).toBe("flow-root");
			expect(longBox.scrollHeight).toBeGreaterThan(longBox.clientHeight + 1);
		} finally {
			await clean(page, project);
		}
	});

	test("every orch page draws the one text as markdown, and unsafe text stays text", async ({
		page,
	}, testInfo) => {
		const project = projectName(testInfo);
		try {
			await gotoWorkspace(page, "/ui/");
			await seed(page, project);

			const pages: readonly {
				readonly url: string;
				readonly name: string;
				readonly preview?: boolean;
			}[] = [
				{ url: `/ui/p/orch/features/md?project=${project}`, name: "feature" },
				{ url: `/ui/p/orch/tasks/md.1?project=${project}`, name: "task" },
				{ url: `/ui/p/orch/questions/Q-1?project=${project}`, name: "question" },
				{ url: `/ui/p/orch/questions/Q-2?project=${project}`, name: "closed-question" },
				{ url: `/ui/p/orch/agents/agent-${project}?project=${project}`, name: "agent" },
				{ url: `/ui/p/orch/actions?project=${project}`, name: "actions" },
				{ url: `/ui/p/orch/questions?project=${project}`, name: "questions", preview: true },
			];
			for (const one of pages) {
				await gotoWorkspace(page, one.url);
				if (one.preview === true) {
					await expectPreview(page.locator(".udl-md").first());
				} else {
					await expectEveryElement(page.locator(".udl-md").first());
				}
				await expectNoRawMarkers(page);
			}
		} finally {
			await clean(page, project);
		}
	});

	test("a long to-do is pictured on the To action page, on its task and in a generated page", async ({
		page,
	}, testInfo) => {
		const project = projectName(testInfo);
		try {
			await gotoWorkspace(page, "/ui/");
			await seed(page, project);

			for (const [size, viewport] of [
				["computer", { width: 1280, height: 900 }],
				["phone", { width: 360, height: 800 }],
			] as const) {
				await page.setViewportSize(viewport);

				await gotoWorkspace(page, `/ui/p/orch/actions?project=${project}`);
				await expectEveryElement(page.locator("#A-1 .udl-md").first());
				await expectNoRawMarkers(page);
				await screenshot(page, testInfo, `actions-${size}`);

				await gotoWorkspace(page, `/ui/p/orch/tasks/md.1?project=${project}`);
				await expectEveryElement(page.locator("#spec .udl-md").first());
				await expectNoRawMarkers(page);
				await screenshot(page, testInfo, `task-${size}`);

				// (The generated page for the orchestrator: its project list draws description and
				// rules as markdown table cells, cut to three lines.)
				await gotoWorkspace(page, "/ui/p/orch/operations");
				await page.getByRole("tab", { name: "operations" }).click();
				const projects = page.locator("article").filter({ hasText: "List the projects" });
				const row = projects.locator("tbody tr").filter({ hasText: project });
				await expectPreview(row.locator(".udl-md").first());
				await expectNoRawMarkers(row);
				await screenshot(page, testInfo, `generated-${size}`);
			}
		} finally {
			await clean(page, project);
		}
	});

	test("unsafe text stays text on the shell's AI page and on a generated page", async ({
		page,
	}, testInfo) => {
		const project = projectName(testInfo);
		const provider = `e2e-md-${testInfo.project.name}`;
		let headers: { "X-UDL-CSRF": string; Origin: string } = { "X-UDL-CSRF": "1", Origin: "" };
		try {
			await gotoWorkspace(page, "/ui/");
			headers = { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin };
			await call(page, "set_project", {
				name: project,
				title: "Unsafe markdown",
				description: UNSAFE,
			});
			const made = await page.request.put("/ai/providers", {
				headers,
				data: {
					name: provider,
					plugin: "openrouter",
					description: UNSAFE,
					options: { url: "http://127.0.0.1:9/api/v1" },
				},
			});
			expect(made.ok(), `set_ai_provider answered ${made.status()}: ${await made.text()}`).toBe(
				true,
			);

			// (The shell's own AI page: its generated list of providers draws the description.)
			await gotoWorkspace(page, "/ui/ai");
			const listed = page.locator("article").filter({ hasText: "List the AI providers" });
			const providerRow = listed.locator("tbody tr").filter({ hasText: provider });
			const shellMarkdown = providerRow.locator(".udl-md").first();
			await expect(shellMarkdown.locator("strong", { hasText: "safe bold" })).toBeVisible();
			expect(await shellMarkdown.locator("script").count()).toBe(0);
			expect(await shellMarkdown.locator("[onerror]").count()).toBe(0);

			// (A generated page: the orchestrator's project list draws the description.)
			await gotoWorkspace(page, "/ui/p/orch/operations");
			await page.getByRole("tab", { name: "operations" }).click();
			const projects = page.locator("article").filter({ hasText: "List the projects" });
			const projectRow = projects.locator("tbody tr").filter({ hasText: project });
			const generatedMarkdown = projectRow.locator(".udl-md").first();
			await expect(generatedMarkdown.locator("strong", { hasText: "safe bold" })).toBeVisible();
			expect(await generatedMarkdown.locator("script").count()).toBe(0);
			expect(await generatedMarkdown.locator("[onerror]").count()).toBe(0);
		} finally {
			await page.request.delete(`/ai/providers/${provider}`, { headers }).catch(() => undefined);
			await clean(page, project);
		}
	});
});
