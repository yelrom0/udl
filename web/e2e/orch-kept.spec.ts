import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 45.16: a page seen in this tab opens at once. Going Board → a task → Board with the board's
 * calls held back draws the kept board without "Reading"; a refused merge list leaves the tasks
 * on the board.
 */

test.use({ storageState: SIGNED_IN });

function named(page: Page, name: string) {
	return page.locator(`.udl-plugin-slot [aria-label="${name}"]`).first();
}

async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

async function seed(page: Page, run: string): Promise<{ task: string; title: string }> {
	await gotoWorkspace(page, "/ui/");
	const feature = `kept-${run}`;
	const task = `${feature}.1`;
	const title = `Kept task ${run}`;
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_feature", { project: "udl", key: feature, title: `Kept screens ${run}` });
	await call(page, "set_task", {
		project: "udl",
		key: task,
		feature,
		title,
	});
	return { task, title };
}

async function cancelTask(page: Page, key: string): Promise<void> {
	const answer = await page.request.post("/plugins/orch/move_task", {
		data: { project: "udl", key, to: "cancelled" },
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	if (!answer.ok()) {
		const said = await answer.text();
		if (!said.includes("already there")) {
			throw new Error(`move_task: ${said}`);
		}
	}
}

test("Board → a task → Board draws the kept board while its calls are held back (45.16)", async ({
	page,
}, testInfo) => {
	const { task, title } = await seed(page, testInfo.project.name);
	try {
		await gotoWorkspace(page, "/ui/p/orch/board");
		await expect(named(page, "Features").getByText(title)).toBeVisible({
			timeout: 15_000,
		});

		await named(page, "Features").locator(`a[href*="${task}"]`).first().click();
		await expect(page.getByRole("heading", { level: 1 })).toContainText(`Task ${task}`);

		// (Hold the board's own calls back; only the project list answers.)
		const held = [
			"list_features",
			"list_tasks",
			"list_agents",
			"suggest",
			"merge_list",
			"progress",
		];
		let release = (): void => {};
		const waiting = new Promise<void>((resolve) => {
			release = resolve;
		});
		for (const name of held) {
			await page.route(`**/plugins/orch/${name}`, async (route) => {
				await waiting;
				await route.continue();
			});
		}

		await page.getByRole("link", { name: "Board", exact: true }).click();
		await expect(named(page, "Features").getByText(title)).toBeVisible({
			timeout: 1000,
		});
		expect(await page.getByText("Reading the board…").count()).toBe(0);
		release();
		await page.unroute("**/plugins/orch/*");
	} finally {
		await cancelTask(page, task);
	}
});

test("a refused merge list only empties its own place, the tasks stay (45.16)", async ({
	page,
}, testInfo) => {
	const { task, title } = await seed(page, testInfo.project.name);
	try {
		await page.route("**/plugins/orch/merge_list", async (route) => {
			await route.fulfill({
				status: 403,
				contentType: "application/json",
				body: JSON.stringify({
					error: { code: "not_allowed", message: "no merge list", hint: "" },
				}),
			});
		});
		await gotoWorkspace(page, "/ui/p/orch/board");
		await expect(named(page, "Features").getByText(title)).toBeVisible({
			timeout: 15_000,
		});
		await expect(named(page, "Features").getByText(task)).toBeVisible();
		await page.unroute("**/plugins/orch/merge_list");
	} finally {
		await cancelTask(page, task);
	}
});

test("resting on Board in the menu loads its store once, with brief (45.16)", async ({
	page,
}, testInfo) => {
	const { task, title } = await seed(page, testInfo.project.name);
	try {
		await gotoWorkspace(page, "/ui/p/orch/agents");
		const asked: Record<string, unknown>[] = [];
		page.on("request", (request) => {
			const url = new URL(request.url());
			if (url.pathname.endsWith("/plugins/orch/list_tasks")) {
				const body: unknown = request.postDataJSON();
				asked.push(
					typeof body === "object" && body !== null ? (body as Record<string, unknown>) : {},
				);
			}
		});
		const board = page.getByRole("link", { name: "Board", exact: true });
		await board.hover();
		await page.waitForTimeout(200);
		await board.click();
		await expect(named(page, "Features").getByText(title)).toBeVisible({
			timeout: 15_000,
		});
		expect(asked).toHaveLength(1);
		expect(asked[0]?.brief).toBe(true);
	} finally {
		await cancelTask(page, task);
	}
});
