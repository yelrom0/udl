import { expect, type Page, test } from "@playwright/test";
import {
	API_KEY,
	acceptPasswordInvite,
	gotoWorkspace,
	hub,
	SIGNED_OUT,
	unique,
	workspaceUrl,
} from "./helpers";

/**
 * 45.57's "Done when", on a real hub: what waits for a person comes to the page they have open,
 * whichever workspace it is from. A chat asks for permission in one workspace while another is
 * open; somebody's role changes while their page is open. Nobody else hears of either.
 */

test.use({ storageState: SIGNED_OUT });

const PASSWORD = "correct horse battery staple";
const owner = { "Content-Type": "application/json", "X-API-Key": API_KEY };

/** The workspace whose chats may run their harness on the hub (the harness's own settings). */
const WORKSHOP = "workshop";

async function asOwner(
	method: string,
	path: string,
	body: unknown,
	also: number | null = null,
): Promise<void> {
	const { url } = hub();
	const answer = await fetch(`${url}${path}`, {
		method,
		headers: owner,
		body: JSON.stringify(body),
	});
	const said = `${path}: ${answer.status} ${await answer.text()}`;
	expect(answer.ok || answer.status === also, said).toBe(true);
}

/** Start a chat of the person signed in to `page`, in `workspace`, whose harness asks at once. */
async function chatThatAsks(page: Page, workspace: string): Promise<void> {
	const { url, controls } = hub();
	const scripted = await fetch(`${controls}/turns`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify([
			{
				when: "tidy up",
				steps: [
					{
						mcp: {
							tool: "orch_chat_ask_permission",
							arguments: { tool_name: "Bash", input: { command: "git clean -n" } },
						},
					},
				],
			},
		]),
	});
	expect(scripted.status).toBe(204);
	const started = await page.request.post(`${url}/plugins/orch/chat_start`, {
		data: { runner: "scripted", host: "local", directory: "/tmp", model: "", text: "tidy up" },
		headers: { "X-UDL-CSRF": "1", Origin: url, "X-UDL-Workspace": workspace },
	});
	expect(started.ok(), await started.text()).toBe(true);
}

test("a chat that asks in one workspace rings in another, and opens there", async ({ page }) => {
	test.setTimeout(90_000);
	const { url } = hub();
	// (Another test's worker may have made it.)
	await asOwner("POST", "/hub/workspaces", { name: WORKSHOP, title: WORKSHOP }, 409);
	const handle = unique("ann");
	await acceptPasswordInvite(page, handle, PASSWORD, { hubAdmin: true });
	await asOwner("PUT", `/hub/members/${handle}`, { workspace: WORKSHOP, role: "admin" });

	await gotoWorkspace(page, `${url}/ui/`);
	const bell = page.getByRole("button", { name: /^(No|\d+) notifications?$/ });
	await expect(bell).toBeVisible();
	await chatThatAsks(page, WORKSHOP);

	// (Nothing was reloaded: the page heard of it from the other workspace.)
	await bell.click();
	const line = page.getByRole("link", { name: /A chat asks to use Bash: tidy up/ });
	await expect(line).toBeVisible();
	await expect(line).toContainText(WORKSHOP);
	await line.click();

	await expect(page).toHaveURL(new RegExp(`/ui/w/${WORKSHOP}/p/orch/inbox`));
	const asked = page.getByLabel("Waiting on you").first();
	await expect(asked).toContainText("git clean -n");
	expect(new URL(page.url()).hash).toBe("");

	await asked.getByRole("button", { name: "Allow once" }).click();
	await expect(page.getByRole("button", { name: "No notifications" })).toBeVisible();
	await expect(page.getByText("Chats that ask for permission")).toHaveCount(0);
});

test("news about somebody's access come to the page they have open, and to nobody else's", async ({
	browser,
	page,
}, testInfo) => {
	test.setTimeout(90_000);
	const { url } = hub();
	const shield = (one: Page) => one.getByRole("button", { name: /^News about your access/ });
	const bell = (one: Page) => one.getByRole("button", { name: /^(No|\d+) notifications?$/ });
	const workspace = unique(`news${testInfo.workerIndex}`);
	await asOwner("POST", "/hub/workspaces", { name: workspace, title: workspace });
	const [ann, ben] = [unique("ann"), unique("ben")];
	await acceptPasswordInvite(page, ann, PASSWORD);
	const context = await browser.newContext();
	try {
		const admin = await context.newPage();
		await acceptPasswordInvite(admin, ben, PASSWORD, { role: "admin", hubAdmin: true });
		for (const one of [page, admin]) {
			await gotoWorkspace(one, workspaceUrl(`${url}/ui/`));
			await expect(bell(one)).toBeVisible();
			await expect(shield(one)).toHaveCount(0);
		}

		await asOwner("PUT", `/hub/members/${ann}`, { workspace, role: "member" });

		await expect(shield(page)).toBeVisible();
		await shield(page).click();
		await expect(page.getByText(`You were added to a workspace: ${workspace}`)).toBeVisible();
		await expect(shield(admin)).toHaveCount(0);
	} finally {
		await context.close();
	}
});
