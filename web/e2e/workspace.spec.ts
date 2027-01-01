import { expect, type Page, test } from "@playwright/test";
import { API_KEY, acceptPasswordInvite, hub, SIGNED_OUT, signOut, unique } from "./helpers";

// 45.11: a hub admin chooses another workspace from the header; the page moves to that
// workspace's address and the same page there when the new workspace has it, else the start
// page. On a phone the menu stands at the top of the phone's menu. Signing in at a plain
// address opens the workspace chosen last.
test.use({ storageState: SIGNED_OUT });

const owner = { "Content-Type": "application/json", "X-API-Key": API_KEY };

async function makeWorkspace(url: string, name: string): Promise<void> {
	const made = await fetch(`${url}/hub/workspaces`, {
		method: "POST",
		headers: owner,
		body: JSON.stringify({ name, title: name }),
	});
	if (made.status !== 201 && made.status !== 409) {
		throw new Error(`could not make the ${name} workspace: ${made.status} ${await made.text()}`);
	}
}

async function makeProject(workspace: string, project: string): Promise<void> {
	const controls = hub().controls;
	const made = await fetch(`${controls}/project`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({ workspace, name: project, title: project }),
	});
	expect(made.ok, await made.text()).toBe(true);
}

async function seedTask(
	url: string,
	workspace: string,
	project: string,
	title: string,
): Promise<void> {
	const inWorkspace = { ...owner, "X-UDL-Workspace": workspace };
	const feature = await fetch(`${url}/plugins/orch/set_feature`, {
		method: "POST",
		headers: inWorkspace,
		body: JSON.stringify({ project, key: "1", title: "Tracker" }),
	});
	expect(feature.ok, await feature.text()).toBe(true);
	const task = await fetch(`${url}/plugins/orch/set_task`, {
		method: "POST",
		headers: inWorkspace,
		body: JSON.stringify({ project, key: "1.1", feature: "1", title }),
	});
	expect(task.ok, await task.text()).toBe(true);
}

async function cancelTask(url: string, workspace: string, project: string): Promise<void> {
	const answer = await fetch(`${url}/plugins/orch/move_task`, {
		method: "POST",
		headers: { ...owner, "X-UDL-Workspace": workspace },
		body: JSON.stringify({ project, key: "1.1", to: "cancelled" }),
	});
	if (!answer.ok) {
		const said = await answer.text();
		if (!said.includes("already there")) {
			throw new Error(`could not cancel the task: ${said}`);
		}
	}
}

/** Open the workspace menu and choose `to`; wait for the load it causes, or for the saved choice
 * when choosing the workspace the page is already in (no reload). */
async function choose(page: Page, from: string, to: string): Promise<void> {
	await page.getByLabel(`Workspace: ${from}`).click();
	if (from === to) {
		await Promise.all([
			page.waitForResponse(
				(response) =>
					response.url().includes("/session/preferences/workspace") &&
					response.request().method() === "PUT",
			),
			page.getByRole("button", { name: to, exact: true }).click(),
		]);
		return;
	}
	await Promise.all([
		page.waitForEvent("load"),
		page.getByRole("button", { name: to, exact: true }).click(),
	]);
}

test("choosing a workspace in the header opens the same page there, else the start page", async ({
	page,
}, testInfo) => {
	const { url } = hub();
	const handle = unique("ws");
	const projectName = `tracker-${testInfo.project.name}-${testInfo.repeatEachIndex}`;
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Workspace Admin",
		hubAdmin: true,
	});
	await makeWorkspace(url, "udl");
	await makeProject("udl", projectName);
	await seedTask(url, "udl", projectName, "Tracker work");
	try {
		await page.goto(`${url}/ui/w/udl/p/orch/board?project=${projectName}`);
		const current = page.getByLabel("Workspace: udl");
		await expect(current).toBeVisible();
		await choose(page, "udl", "default");
		await expect(page).toHaveURL(/\/ui\/w\/default\/p\/orch\/board(\?.*)?$/);
		expect(new URL(page.url()).searchParams.get("project")).not.toBe(projectName);
		await choose(page, "default", "udl");
		await expect(page).toHaveURL(/\/ui\/w\/udl\/p\/orch\/board(\?.*)?$/);
		const back = new URL(page.url()).searchParams.get("project");
		expect(back === null || back === projectName).toBe(true);
		await page.goto(`${url}/ui/w/udl/p/orch/board?project=${projectName}`);
		await expect(page.getByText("Tracker work")).toBeVisible({ timeout: 15_000 });

		// A page of one thing belongs to its workspace: changing workspace opens the start page.
		await page.goto(`${url}/ui/w/udl/p/orch/tasks/1.1?project=${projectName}`);
		await expect(page.getByLabel("Workspace: udl")).toBeVisible();
		await choose(page, "udl", "default");
		await expect(page).toHaveURL(/\/ui\/w\/default\/$/);

		await page.goto(`${url}/ui/w/udl/`);
		await choose(page, "udl", "udl");
		await page.setViewportSize({ width: 360, height: 800 });
		await page.goto(`${url}/ui/w/udl/`);
		await page.getByRole("button", { name: "Menu" }).click();
		const inPhoneMenu = page.getByLabel("Workspace: udl");
		await expect(inPhoneMenu).toBeVisible();
		const box = await inPhoneMenu.boundingBox();
		expect(box?.y ?? 999).toBeLessThan(140);

		await page.goto(`${url}/ui/`);
		await expect(page).toHaveURL(/\/ui\/w\/udl\/?$/);
	} finally {
		await cancelTask(url, "udl", projectName);
	}
});

test("signing in at the plain address opens the workspace chosen last, and back returns to the one before", async ({
	page,
}) => {
	const { url } = hub();
	const handle = unique("ws-login");
	const password = "correct horse battery";
	const codes = await acceptPasswordInvite(page, handle, password, {
		name: "Workspace Chooser",
		hubAdmin: true,
	});
	await makeWorkspace(url, "udl");
	await page.goto(`${url}/ui/w/default/accounts`);
	await expect(page.getByLabel("Workspace: default")).toBeVisible();
	await choose(page, "default", "udl");
	await expect(page).toHaveURL(/\/ui\/w\/udl\/accounts$/);
	await page.goBack();
	await expect(page).toHaveURL(/\/ui\/w\/default\/accounts$/);

	await choose(page, "default", "udl");
	await expect(page).toHaveURL(/\/ui\/w\/udl\/accounts$/);
	await signOut(page);
	await page.goto(`${url}/ui/`);
	await expect(page.getByLabel("Handle or email")).toBeVisible();
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(codes[0] ?? "");
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page).toHaveURL(/\/ui\/w\/udl\/(?:$|[^?])/);
	await expect(page.getByLabel("Workspace: udl")).toBeVisible();
});

test("two tabs show two workspaces side by side, and a copied link opens in its own workspace", async ({
	page,
	context,
}) => {
	const { url } = hub();
	const handle = unique("ws-tabs");
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Two Tabs",
		hubAdmin: true,
	});
	await makeWorkspace(url, "udl");
	const second = await context.newPage();
	await page.goto(`${url}/ui/w/default/accounts`);
	await second.goto(`${url}/ui/w/udl/accounts`);
	await expect(page.getByLabel("Workspace: default")).toBeVisible();
	await expect(second.getByLabel("Workspace: udl")).toBeVisible();
	await expect(page.getByRole("heading", { level: 1, name: "Accounts" })).toBeVisible();
	await expect(second.getByRole("heading", { level: 1, name: "Accounts" })).toBeVisible();
	await page.reload();
	await expect(page.getByLabel("Workspace: default")).toBeVisible();
	await expect(second.getByLabel("Workspace: udl")).toBeVisible();

	const copied = second.url();
	const third = await context.newPage();
	await third.goto(copied);
	await expect(third).toHaveURL(/\/ui\/w\/udl\/accounts$/);
	await expect(third.getByLabel("Workspace: udl")).toBeVisible();
	await expect(third.getByRole("heading", { level: 1, name: "Accounts" })).toBeVisible();
	await third.close();
	await second.close();
});

test("the workspace menu opens inside the window (45.13)", async ({ page }) => {
	const { url } = hub();
	const handle = unique("ws-menu");
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Menu Viewer",
		hubAdmin: true,
	});
	await makeWorkspace(url, "udl");
	for (const width of [1280, 800]) {
		await page.setViewportSize({ width, height: 844 });
		for (const workspace of ["default", "udl"]) {
			await page.goto(`${url}/ui/w/${workspace}/`);
			if (width < 1024) {
				await page.getByRole("button", { name: "Menu" }).click();
			}
			const button = page.getByLabel(`Workspace: ${workspace}`);
			await expect(button).toBeVisible();
			await button.click();
			for (const name of ["default", "udl"]) {
				await expect(page.getByRole("button", { name, exact: true })).toBeInViewport({
					ratio: 1,
				});
			}
			await page.keyboard.press("Escape");
		}
	}
	await page.setViewportSize({ width: 360, height: 800 });
	await page.goto(`${url}/ui/w/udl/`);
	await page.getByRole("button", { name: "Menu" }).click();
	const button = page.getByLabel("Workspace: udl");
	await expect(button).toBeVisible();
	await button.click();
	for (const name of ["default", "udl"]) {
		await expect(page.getByRole("button", { name, exact: true })).toBeInViewport({
			ratio: 1,
		});
	}
});

test("a tap beside the phone menu closes it (45.13)", async ({ page }) => {
	const { url } = hub();
	const handle = unique("ws-tap");
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Menu Tapper",
		hubAdmin: true,
	});
	await makeWorkspace(url, "udl");
	await page.setViewportSize({ width: 360, height: 800 });
	await page.goto(`${url}/ui/w/udl/`);
	await page.getByRole("button", { name: "Menu" }).click();
	await expect(page.locator("#nav")).toBeChecked();
	await expect(page.getByLabel("Workspace: udl")).toBeVisible();
	await expect
		.poll(async () => (await page.locator(".drawer-side > div").first().boundingBox())?.x ?? -1)
		.toBe(0);
	await page.mouse.click(340, 400);
	await expect(page.locator("#nav")).not.toBeChecked();
	await expect(page.locator(".drawer-overlay")).toBeHidden();
});

test("a hub admin renames a workspace on the Hub page, and its old address goes on (57.10)", async ({
	page,
}) => {
	const { url } = hub();
	const old = unique("ws-old");
	const now = unique("ws-new");
	await acceptPasswordInvite(page, unique("ws-rename"), "correct horse battery", {
		name: "Workspace Renamer",
		hubAdmin: true,
	});
	await makeWorkspace(url, old);
	try {
		await page.goto(`${url}/ui/w/${old}/p/hub-admin/`);
		await expect(page.getByLabel(`Workspace: ${old}`)).toBeVisible();
		const card = page.locator("article").filter({
			has: page.getByRole("heading", { name: "Rename a workspace" }),
		});
		await card.getByRole("textbox", { name: "Workspace" }).fill(old);
		await card.getByRole("textbox", { name: "New name" }).fill(now);
		const [answer] = await Promise.all([
			page.waitForResponse((response) => response.url().includes(`/hub/workspaces/${old}/rename`)),
			card.getByRole("button", { name: "Run" }).click(),
		]);
		expect(answer.status(), await answer.text()).toBe(200);

		await page.goto(`${url}/ui/w/${old}/accounts?a=1`);
		await expect(page).toHaveURL(`${url}/ui/w/${now}/accounts?a=1`);
		await expect(page.getByLabel(`Workspace: ${now}`)).toBeVisible();
		await expect(page.getByRole("heading", { level: 1, name: "Accounts" })).toBeVisible();
	} finally {
		await fetch(`${url}/hub/workspaces/${now}?confirm=${now}`, {
			method: "DELETE",
			headers: owner,
		});
	}
});
