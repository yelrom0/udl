import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.20 in a real browser: a plugin's page is drawn in a shadow root, so finding the row by
 * `document.getElementById` finds nothing there. Twenty rows deep, coming in at the last row's
 * address scrolls it into the viewport on the To action page and the Merge page, and from the
 * bell's pop-out for a to-do. No link leads a to-do to `/tasks/A-…`.
 */

async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

function actions(count: number): Record<string, unknown>[] {
	return Array.from({ length: count }, (_, index) => ({
		key: `A-${index + 1}`,
		title: `To-do ${index + 1}`,
		text: "",
		when: "now",
		after: null,
		task: null,
		agent: null,
		assignee: null,
	}));
}

function mergeRows(count: number): Record<string, unknown>[] {
	return Array.from({ length: count }, (_, index) => ({
		project: "udl",
		task: `M-${index + 1}`,
		feature: "45",
		title: `Pull ${index + 1}`,
		number: index + 1,
		repo: "acme/widgets",
		url: `https://github.com/acme/widgets/pull/${index + 1}`,
		sha: `sha-${index + 1}`,
		checks: "pass",
		review: "approve",
		merged_by: "",
		state: "ready",
		blockers: [],
		followed: [],
		merger: null,
	}));
}

function inboxBody(
	actionRows: Record<string, unknown>[],
	readyRows: Record<string, unknown>[] = [],
): Record<string, unknown> {
	return {
		project: "udl",
		who: "me",
		auto_merge: false,
		merger: null,
		merge: {
			project: "udl",
			auto_merge: false,
			merger: null,
			ready: readyRows,
			coming: [],
			held: [],
			done: [],
		},
		questions: [],
		actions: actionRows,
		agents: [],
		updated_at: new Date().toISOString(),
	};
}

test("coming in at the twentieth to-do's address scrolls it into view in the shadow root (45.20)", async ({
	page,
}) => {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await page.route("**/plugins/orch/inbox", (route) =>
		route.fulfill({ json: inboxBody(actions(20)) }),
	);
	await gotoWorkspace(page, "/ui/p/orch/actions?project=udl#A-20");
	const last = page.locator("#A-20");
	await expect(last).toBeVisible();
	await expect(last).toBeInViewport();
});

test("coming in at the twentieth pull's address scrolls it into view in the shadow root (45.20)", async ({
	page,
}) => {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await page.route("**/plugins/orch/inbox", (route) =>
		route.fulfill({ json: inboxBody([], mergeRows(20)) }),
	);
	await gotoWorkspace(page, "/ui/p/orch/merge#merge-M-20");
	const last = page.locator("#merge-M-20");
	await expect(last).toBeVisible();
	await expect(last).toBeInViewport();
});

test("the bell's to-do link leads to its row on To action, not to /tasks/A-…, and scrolls it into view", async ({
	page,
}) => {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await page.route("**/plugins/orch/inbox", (route) =>
		route.fulfill({ json: inboxBody(actions(20)) }),
	);
	await page.route("**/plugins/orch/waiting*", (route) =>
		route.fulfill({
			json: {
				lines: [
					{
						kind: "action",
						key: "A-20",
						title: "To-do 20",
						project: "udl",
						blocking: false,
						since: "2026-12-26T00:00:00Z",
						task: null,
					},
				],
				updated_at: "2026-12-26T00:00:00Z",
			},
		}),
	);
	await gotoWorkspace(page, "/ui/p/orch/inbox");
	await page.getByRole("button", { name: "1 thing waits on you" }).click();
	const dialog = page.getByRole("dialog", { name: "What waits on you" });
	const link = dialog.getByRole("link", { name: /^A-20 / });
	await expect(link).toBeVisible();
	await expect(link).toHaveAttribute("href", "/ui/w/default/p/orch/actions?project=udl#A-20");
	const hrefs = await page
		.locator("a")
		.evaluateAll((all) => all.map((one) => one.getAttribute("href") ?? ""));
	expect(hrefs.filter((one) => /\/tasks\/A-/.test(one))).toEqual([]);

	await link.click();
	await expect(page).toHaveURL(/\/p\/orch\/actions(\?.*)?#A-20$/);
	const row = page.locator("#A-20");
	await expect(row).toBeVisible();
	await expect(row).toBeInViewport();
});
