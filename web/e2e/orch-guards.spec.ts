import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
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
let checkout: string | null = null;

test.afterEach(async ({ page }) => {
	if (repo === null) {
		return;
	}
	const name = repo;
	repo = null;
	if (checkout !== null) {
		rmSync(checkout, { recursive: true, force: true });
		checkout = null;
	}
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
		checkout = mkdtempSync(join(tmpdir(), "udl-guards-"));
		writeFileSync(join(checkout, "Makefile"), "check:\n\t@true\n");
		await call(page, "set_project", { name: "udl", title: "udl" });
		await call(page, "set_repo", {
			project: "udl",
			name: repo,
			github: "acme/widgets",
			account: "github:work",
			checkouts: { local: checkout },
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

		const checkRow = section.locator("li").filter({ hasText: "check" }).last();
		await checkRow.getByRole("button", { name: "Edit" }).click();
		const quoted = "python3 -c 'print(1)'";
		await page.getByLabel("Command").fill(quoted);
		await page.getByRole("button", { name: "Save guard" }).click();
		await expect(checkRow.locator("code")).toContainText("print(1)");
		await checkRow.getByRole("button", { name: "Back to the default check" }).click();
		await expect(checkRow.locator("code")).toHaveText("make check");
	});
}

test("a person without admin rights sees the guards and no control", async ({ page }) => {
	repo = `guards-viewer-${testInfoSafe()}`;
	await page.route("**/plugins/orch/list_guards*", async (route) => {
		const answer = await route.fetch();
		const json = (await answer.json()) as { may_change?: boolean };
		json.may_change = false;
		await route.fulfill({ response: answer, json });
	});
	await page.setViewportSize({ width: 1280, height: 900 });
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	await call(page, "set_repo", {
		project: "udl",
		name: repo,
		github: "acme/widgets",
		account: "github:work",
	});
	await call(page, "set_guard", {
		project: "udl",
		repo,
		name: "gate",
		guard: { command: ["make", "check"] },
	});
	await gotoWorkspace(page, "/ui/p/orch/guards?project=udl");
	await expect(page.getByRole("heading", { level: 1, name: "Guards" })).toBeVisible();
	const section = page.getByRole("region", { name: repo });
	await expect(section).toBeVisible();
	await expect(section.getByText("make check")).toBeVisible();
	await expect(page.getByRole("button", { name: "Add guard" })).toHaveCount(0);
	await expect(section.getByRole("button", { name: "Edit" })).toHaveCount(0);
	await expect(section.getByRole("button", { name: "Remove" })).toHaveCount(0);
});

function testInfoSafe(): string {
	return `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
}
