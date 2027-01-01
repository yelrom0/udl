import { expect, type Page, test } from "@playwright/test";
import { API_KEY, acceptPasswordInvite, gotoWorkspace, hub, SIGNED_IN, unique } from "./helpers";

/**
 * 45.12's proof in a real browser: with two projects, the project menu in udl's header chooses
 * one from any page; pages that need no project stay as they are, and the next page that needs
 * one opens in the chosen project. The menu searches by name and title and works from the
 * keyboard.
 */

test.use({ storageState: SIGNED_IN });

const SECOND = "z-e2e-second";

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
	return answer.json();
}

async function cancelTask(page: Page, project: string, key: string): Promise<void> {
	const answer = await page.request.post("/plugins/orch/move_task", {
		data: { project, key, to: "cancelled" },
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	const said = await answer.text();
	if (!answer.ok() && !said.includes("already there")) {
		throw new Error(`could not cancel the task: ${said}`);
	}
}

/** Two projects, the second with a feature of its own so a board opened there is distinct. */
async function seed(page: Page): Promise<void> {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_project", { name: SECOND, title: "The Second Project" });
	await call(page, "set_feature", {
		project: SECOND,
		key: "second-feature",
		title: "Only in the second project",
		spec: "What the second project is for.",
	});
}

test.afterEach(async ({ page }) => {
	try {
		await call(page, "delete_project", { name: SECOND });
	} catch {
		// (The page may already be gone when a test failed before seeding.)
	}
});

test("the header fits with two projects and two workspaces at every width (45.12)", async ({
	page,
}) => {
	await page.route("**/session/workspaces", (route) =>
		route.fulfill({ json: { workspaces: ["default", "udl"] } }),
	);
	await seed(page);
	for (const width of [320, 360, 390, 768, 1024, 1280, 1600]) {
		await page.setViewportSize({ width, height: 844 });
		await gotoWorkspace(page, "/ui/p/orch/board?project=udl");
		if (width < 1024) {
			await page.locator("header.udl-header").getByRole("button", { name: "Menu" }).click();
		}
		await expect(page.getByRole("button", { name: "udl", exact: true })).toBeVisible();
		const measured = await page.evaluate(() => {
			const header = document.querySelector("header.udl-header");
			if (header === null) {
				return null;
			}
			const box = header.getBoundingClientRect();
			const items = [...header.querySelectorAll("a, button, select")].filter((element) => {
				const rect = element.getBoundingClientRect();
				return rect.width > 0 && rect.height > 0;
			});
			return {
				box: { x: box.x, width: box.width, height: box.height },
				layoutWidth: header.parentElement?.clientWidth ?? document.documentElement.clientWidth,
				outside: items.filter((element) => {
					const rect = element.getBoundingClientRect();
					return rect.x < box.x - 0.5 || rect.x + rect.width > box.x + box.width + 0.5;
				}).length,
				scroll: document.documentElement.scrollWidth <= window.innerWidth,
			};
		});
		expect(measured).not.toBeNull();
		if (measured === null) {
			continue;
		}
		expect(measured.box.width).toBeCloseTo(measured.layoutWidth, 0);
		expect(measured.box.x + measured.box.width).toBeLessThanOrEqual(width + 0.5);
		expect(measured.box.height).toBeLessThanOrEqual(48.5);
		expect(measured.outside, `outside at ${width}`).toBe(0);
		expect(measured.scroll, `scroll at ${width}`).toBe(true);
		if (width < 1024) {
			await page.locator("header.udl-header").getByRole("button", { name: "Menu" }).click();
		}
	}
});

test("a project chosen on a page that needs none stays there, and the next board opens in it (45.12)", async ({
	page,
}) => {
	await seed(page);
	await gotoWorkspace(page, "/ui/settings");
	await expect(page.getByRole("button", { name: "udl", exact: true })).toBeVisible();
	const before = page.url();
	await page.getByRole("button", { name: "udl", exact: true }).click();
	await page.getByRole("combobox", { name: "Search projects" }).fill("Second");
	await page.getByRole("option", { name: /The Second Project/ }).click();
	await expect(page).toHaveURL(before);

	await gotoWorkspace(page, "/ui/p/orch/board");
	await expect(
		page.locator(".udl-plugin-slot").getByText("Only in the second project"),
	).toBeVisible();
	await expect(page).toHaveURL(/project=z-e2e-second/);
});

test("the board follows the project chosen in the menu, with the search and the keyboard (45.12)", async ({
	page,
}) => {
	await seed(page);
	await gotoWorkspace(page, "/ui/p/orch/board?project=udl");
	const menu = page.getByRole("button", { name: "udl", exact: true });
	await expect(menu).toBeVisible();
	await menu.click();
	const field = page.getByRole("combobox", { name: "Search projects" });
	await expect(field).toBeFocused();
	await field.fill("Second");
	await expect(page.getByRole("option", { name: /The Second Project/ })).toBeVisible();
	await field.press("Enter");
	await expect(page).toHaveURL(/project=z-e2e-second/);
	await expect(
		page.locator(".udl-plugin-slot").getByText("Only in the second project"),
	).toBeVisible();
});

test("with the chat open, choosing on a task's page keeps its address and the board next opens in the new project (45.12)", async ({
	page,
}) => {
	await seed(page);
	await call(page, "set_feature", { project: "udl", key: "first-feature", title: "First feature" });
	await call(page, "set_task", {
		project: "udl",
		key: "first-feature.1",
		feature: "first-feature",
		title: "A task in udl",
	});
	try {
		await gotoWorkspace(page, "/ui/p/orch/board?project=udl");
		await page.getByRole("link", { name: /A task in udl/ }).click();
		await expect(page).toHaveURL(
			/\/ui\/w\/default\/p\/orch\/tasks\/first-feature\.1\?project=udl$/,
		);
		await page.getByRole("button", { name: "Chat" }).click();
		await expect(page.getByRole("complementary", { name: "Chat" })).toBeVisible();
		// (The chat's key list reads the chosen project but leaves this page's address alone.)
		await expect(page).toHaveURL(
			/\/ui\/w\/default\/p\/orch\/tasks\/first-feature\.1\?project=udl$/,
		);
		const before = page.url();
		await page.getByRole("button", { name: "udl", exact: true }).click();
		await page.getByRole("option", { name: /The Second Project/ }).click();
		await expect(page).toHaveURL(before);
		await expect(page.getByRole("button", { name: SECOND, exact: true })).toBeVisible();
		await gotoWorkspace(page, "/ui/p/orch/board");
		await expect(
			page.locator(".udl-plugin-slot").getByText("Only in the second project"),
		).toBeVisible();
	} finally {
		await cancelTask(page, "udl", "first-feature.1");
	}
});

test("choosing another project on a question's page opens that project's Q&A list (45.12)", async ({
	page,
}) => {
	await seed(page);
	await call(page, "set_feature", { project: "udl", key: "q-open", title: "Question feature" });
	await call(page, "set_task", {
		project: "udl",
		key: "q-open.1",
		feature: "q-open",
		title: "A task with a question",
	});
	const asked = (await call(page, "ask", {
		project: "udl",
		task: "q-open.1",
		title: "Only in the first project",
		text: "This question exists in udl only.",
		blocking: false,
	})) as { key?: string };
	const key = asked.key ?? "";
	expect(key).not.toBe("");
	try {
		await gotoWorkspace(page, `/ui/p/orch/questions/${key}?project=udl`);
		await expect(page.getByRole("heading", { level: 1, name: "Q&A" })).toBeVisible();
		await expect(page.getByRole("heading", { name: "Only in the first project" })).toBeVisible();
		await page.getByRole("button", { name: "udl", exact: true }).click();
		await page.getByRole("option", { name: /The Second Project/ }).click();
		await expect(page).toHaveURL(/\/p\/orch\/questions\?project=z-e2e-second/);
		await expect(page.getByRole("heading", { level: 1, name: "Q&A" })).toBeVisible();
		await expect(page.getByRole("alert")).toHaveCount(0);
		await expect(page.getByRole("heading", { name: "Only in the first project" })).toHaveCount(0);
	} finally {
		await cancelTask(page, "udl", "q-open.1");
		try {
			await call(page, "answer", { project: "udl", key, answer: "done" });
		} catch {
			// (The question may not have been asked when the test failed before that.)
		}
	}
});

test("the project menu stays inside the window at every width, with a long workspace name beside it (45.13)", async ({
	page,
}) => {
	const { url, controls } = hub();
	const handle = unique("proj-menu");
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Project Menu Viewer",
		hubAdmin: true,
	});
	const longWorkspace = "a-very-long-workspace-name-that-takes";
	const owner = { "Content-Type": "application/json", "X-API-Key": API_KEY };
	const made = await fetch(`${url}/hub/workspaces`, {
		method: "POST",
		headers: owner,
		body: JSON.stringify({ name: longWorkspace, title: longWorkspace }),
	});
	if (made.status !== 201 && made.status !== 409) {
		throw new Error(`could not make the workspace: ${made.status} ${await made.text()}`);
	}
	for (const [name, title] of [
		["udl", "udl"],
		[SECOND, "The Second Project"],
	]) {
		const answer = await fetch(`${controls}/project`, {
			method: "POST",
			headers: { "Content-Type": "application/json" },
			body: JSON.stringify({ workspace: longWorkspace, name, title }),
		});
		expect(answer.ok, await answer.text()).toBe(true);
	}
	try {
		for (const width of [1280, 800, 640, 360, 320]) {
			await page.setViewportSize({ width, height: 844 });
			await page.goto(`${url}/ui/w/${longWorkspace}/p/orch/board?project=udl`);
			if (width < 1024) {
				await page.locator("header.udl-header").getByRole("button", { name: "Menu" }).click();
			}
			const menu = page.getByRole("button", { name: "udl", exact: true });
			await expect(menu).toBeVisible();
			if (width < 1024) {
				const wrap = await page.locator(".drawer-side > div").first().boundingBox();
				const workspaceButton = await page.getByLabel(`Workspace: ${longWorkspace}`).boundingBox();
				const projectButton = await menu.boundingBox();
				expect(wrap).not.toBeNull();
				expect(workspaceButton).not.toBeNull();
				expect(projectButton).not.toBeNull();
				if (wrap !== null && workspaceButton !== null && projectButton !== null) {
					expect(workspaceButton.x).toBeGreaterThanOrEqual(wrap.x - 0.5);
					expect(workspaceButton.x + workspaceButton.width).toBeLessThanOrEqual(
						wrap.x + wrap.width + 0.5,
					);
					expect(projectButton.x).toBeGreaterThanOrEqual(wrap.x - 0.5);
					expect(projectButton.x + projectButton.width).toBeLessThanOrEqual(
						wrap.x + wrap.width + 0.5,
					);
				}
				expect(
					await page
						.getByLabel(`Workspace: ${longWorkspace}`)
						.evaluate((element) => element.scrollWidth > element.clientWidth),
				).toBe(true);
			}
			await menu.click();
			await expect(page.getByRole("combobox", { name: "Search projects" })).toBeInViewport({
				ratio: 1,
			});
			for (const option of await page
				.getByRole("listbox", { name: "Projects" })
				.getByRole("option")
				.all()) {
				await expect(option).toBeInViewport({ ratio: 1 });
			}
			await page.keyboard.press("Escape");
			if (width < 1024) {
				await page.locator("header.udl-header").getByRole("button", { name: "Menu" }).click();
			}
		}
	} finally {
		await fetch(`${url}/hub/workspaces/${longWorkspace}?confirm=${longWorkspace}`, {
			method: "DELETE",
			headers: owner,
		}).catch(() => {});
	}
});

test("a feature opens from the board, by its address and after a reload, in its own project (45.51)", async ({
	page,
}) => {
	await seed(page);
	await gotoWorkspace(page, `/ui/p/orch/board?project=${SECOND}`);
	const feature = page.locator(".udl-plugin-slot");
	await feature.getByRole("link", { name: /Only in the second project/ }).click();
	await expect(page).toHaveURL(/features\/second-feature\?project=z-e2e-second$/);
	await expect(feature.getByText("What the second project is for.")).toBeVisible();
	await page.reload();
	await expect(feature.getByText("What the second project is for.")).toBeVisible();

	// (Without a project in its address, it is the one chosen last; the address then says it.)
	await gotoWorkspace(page, "/ui/p/orch/features/second-feature");
	await expect(feature.getByText("What the second project is for.")).toBeVisible();
	await expect(page).toHaveURL(/features\/second-feature\?project=z-e2e-second$/);
});
