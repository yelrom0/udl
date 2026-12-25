import { expect, test } from "@playwright/test";
import { API_KEY, acceptPasswordInvite, hub, SIGNED_OUT, unique } from "./helpers";

// 45.11: a hub admin chooses another workspace from the header; the page moves to that
// workspace's address and the same page there. On a phone the menu stands at the top of the
// phone's menu. The task seeded for the board is cancelled afterwards so nothing is left open.
test.use({ storageState: SIGNED_OUT });

test("choosing a workspace in the header opens the same page there", async ({ page }, testInfo) => {
	const { url, controls } = hub();
	const handle = unique("ws");
	const projectName = `tracker-${testInfo.project.name}`;
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Workspace Admin",
		hubAdmin: true,
	});
	const owner = { "Content-Type": "application/json", "X-API-Key": API_KEY };
	const made = await fetch(`${url}/hub/workspaces`, {
		method: "POST",
		headers: owner,
		body: JSON.stringify({ name: "udl", title: "udl" }),
	});
	if (made.status !== 201 && made.status !== 409) {
		throw new Error(`could not make the udl workspace: ${made.status} ${await made.text()}`);
	}
	const project = await fetch(`${controls}/project`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({ workspace: "udl", name: projectName, title: projectName }),
	});
	expect(project.ok, await project.text()).toBe(true);
	const inUdl = { ...owner, "X-UDL-Workspace": "udl" };
	const feature = await fetch(`${url}/plugins/orch/set_feature`, {
		method: "POST",
		headers: inUdl,
		body: JSON.stringify({ project: projectName, key: "1", title: "Tracker" }),
	});
	expect(feature.ok, await feature.text()).toBe(true);
	const task = await fetch(`${url}/plugins/orch/set_task`, {
		method: "POST",
		headers: inUdl,
		body: JSON.stringify({ project: projectName, key: "1.1", feature: "1", title: "Tracker work" }),
	});
	expect(task.ok, await task.text()).toBe(true);
	try {
		await page.goto(`${url}/ui/w/udl/p/orch/board?project=${projectName}`);
		const current = page.getByLabel("Workspace: udl");
		await expect(current).toBeVisible();
		await current.click();
		await page.getByRole("button", { name: "default", exact: true }).click();
		await expect(page).toHaveURL(
			new RegExp(`/ui/w/default/p/orch/board\\?project=${projectName}$`),
		);
		await page.getByLabel("Workspace: default").click();
		await page.getByRole("button", { name: "udl", exact: true }).click();
		await expect(page).toHaveURL(new RegExp(`/ui/w/udl/p/orch/board\\?project=${projectName}$`));
		await expect(page.getByText("Tracker work")).toBeVisible({ timeout: 15_000 });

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
		const answer = await fetch(`${url}/plugins/orch/move_task`, {
			method: "POST",
			headers: inUdl,
			body: JSON.stringify({ project: projectName, key: "1.1", to: "cancelled" }),
		});
		expect(answer.ok, await answer.text()).toBe(true);
	}
});
