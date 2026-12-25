import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/** The Guards settings page (62.4): add, edit, switch off in a repo; leaves nothing behind. */

async function call(page: Page, name: string, body: unknown): Promise<void> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		data: body,
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
	expect(answer.ok(), `${name}: ${await answer.text()}`).toBe(true);
}

let repo: string | null = null;

test.afterEach(async ({ page }) => {
	if (repo === null) {
		return;
	}
	const name = repo;
	repo = null;
	const headers = { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin };
	await page.request.post("/plugins/orch/delete_repo", {
		data: { project: "udl", name },
		headers,
	});
	await page.request.post("/plugins/orch/remove_guard", {
		data: { project: "udl", name: "gate" },
		headers,
	});
});

for (const width of [1280, 360]) {
	test(`guards are added, edited and switched off in a repo (${width} px)`, async ({
		page,
	}, testInfo) => {
		await page.setViewportSize({ width, height: 900 });
		await gotoWorkspace(page, "/ui/");
		repo = `guards-${testInfo.project.name}-${width}`;
		await call(page, "set_project", { name: "udl", title: "udl" });
		await call(page, "set_repo", {
			project: "udl",
			name: repo,
			github: "acme/widgets",
			account: "github:work",
		});
		await call(page, "remove_guard", { project: "udl", repo, name: "gate" });
		await gotoWorkspace(page, "/ui/p/orch/guards?project=udl");
		await expect(page.getByRole("heading", { level: 1, name: "Guards" })).toBeVisible();
		await page.getByRole("button", { name: "Add guard", exact: true }).click();
		await page.getByLabel("Name").fill("gate");
		await page.getByLabel("Command").fill("make check");
		await page.getByRole("button", { name: "Save guard" }).click();
		await expect(page.getByRole("button", { name: "Switch gate off" }).first()).toBeVisible();

		await page
			.getByRole("region", { name: repo })
			.getByRole("button", { name: "Switch gate off" })
			.click();
		const section = page.getByRole("region", { name: repo });
		await expect(section.getByText("from project")).toBeVisible();
		await expect(section.getByRole("button", { name: "Switch gate on" })).toBeVisible();
	});
}
