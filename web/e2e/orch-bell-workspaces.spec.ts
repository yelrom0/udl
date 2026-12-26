import { expect, test } from "@playwright/test";
import { API_KEY, acceptPasswordInvite, hub, SIGNED_OUT, unique } from "./helpers";

// 45.17: the bell shows what waits in every workspace a person may open; a click opens the
// question in its own workspace with its project chosen, and on a phone the list stays in view.

test.use({ storageState: SIGNED_OUT });

const owner = { "Content-Type": "application/json", "X-API-Key": API_KEY };

async function makeWorkspace(url: string, name: string): Promise<void> {
	const made = await fetch(`${url}/hub/workspaces`, {
		method: "POST",
		headers: owner,
		body: JSON.stringify({ name, title: name }),
	});
	if (made.status !== 201 && made.status !== 409) {
		throw new Error(`could not make ${name}: ${made.status} ${await made.text()}`);
	}
}

async function seedIn(url: string, workspace: string, project: string): Promise<string> {
	const headers = { ...owner, "X-UDL-Workspace": workspace };
	const feature = await fetch(`${url}/plugins/orch/set_feature`, {
		method: "POST",
		headers,
		body: JSON.stringify({ project, key: "1", title: "Tracker" }),
	});
	expect(feature.ok, await feature.text()).toBe(true);
	const task = await fetch(`${url}/plugins/orch/set_task`, {
		method: "POST",
		headers,
		body: JSON.stringify({ project, key: "1.1", feature: "1", title: "Work" }),
	});
	expect(task.ok, await task.text()).toBe(true);
	const question = await fetch(`${url}/plugins/orch/ask`, {
		method: "POST",
		headers,
		body: JSON.stringify({
			project,
			task: "1.1",
			title: "Across workspaces",
			text: "",
			options: [],
			blocking: true,
		}),
	});
	if (!question.ok) {
		throw new Error(`ask answered ${question.status()}: ${await question.text()}`);
	}
	const answer = (await question.json()) as { key?: string };
	expect(answer.key).toBeTruthy();
	return answer.key ?? "";
}

test("a bell line from another workspace opens its question there with its project chosen", async ({
	page,
}, testInfo) => {
	const { url } = hub();
	const workspace = unique(`bell${testInfo.workerIndex}`);
	const project = "proj";
	const handle = unique("bell-admin");
	await acceptPasswordInvite(page, handle, "correct horse battery", {
		name: "Bell Admin",
		hubAdmin: true,
	});
	await makeWorkspace(url, workspace);
	const made = await fetch(`${hub().controls}/project`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({ workspace, name: project, title: project }),
	});
	expect(made.ok, await made.text()).toBe(true);
	const key = await seedIn(url, workspace, project);

	await page.setViewportSize({ width: 360, height: 800 });
	await page.goto(`${url}/ui/w/default/`);
	const bell = page.getByRole("button", { name: /things? wait|thing waits/ });
	await expect(bell).toBeVisible();
	await expect
		.poll(async () => await bell.getAttribute("aria-label"), { timeout: 15_000 })
		.toMatch(/^[1-9]/);
	await bell.click();
	const link = page.getByRole("link", {
		name: new RegExp(`^${key}.*Across workspaces ${workspace} › ${project}`),
	});
	await expect(link).toBeVisible();
	await expect(link).toBeInViewport({ ratio: 1 });
	await link.click();
	await expect(page).toHaveURL(new RegExp(`/ui/w/${workspace}/p/orch/questions/${key}`));
	await expect(page.getByRole("heading", { name: "Across workspaces" })).toBeVisible();
	expect(
		await page.evaluate((name) => localStorage.getItem(`udl.orch.project:${name}`), workspace),
	).toBe(project);

	await fetch(`${url}/plugins/orch/move_task`, {
		method: "POST",
		headers: { ...owner, "X-UDL-Workspace": workspace },
		body: JSON.stringify({ project, key: "1.1", to: "cancelled" }),
	});
});
