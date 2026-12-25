import { readFileSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";

/** 62.3: a GitHub account's signing key: make it, see its public half and steps, replace, remove. */

function harness(): { url: string; token: string } {
	const path = process.env.UDL_E2E_GITHUB;
	if (path === undefined) {
		throw new Error("the harness did not say where it wrote the fake GitHub's address");
	}
	return JSON.parse(readFileSync(path, "utf8")) as { url: string; token: string };
}

async function connected(page: Page, name: string): Promise<void> {
	const github = harness();
	const answer = await page.request.post("/accounts", {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: {
			integration: "github",
			name,
			method: "tokens",
			options: { repos: ["acme/widgets"], api_url: github.url },
			tokens: { token: github.token },
			reconnect: true,
		},
	});
	expect(answer.ok(), `connect answered ${answer.status()}: ${await answer.text()}`).toBe(true);
}

async function disconnect(page: Page, name: string): Promise<void> {
	await page.request.delete(`/accounts/github:${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
	});
}

test.afterEach(async ({ page }, testInfo) => {
	await disconnect(page, `sign-${testInfo.project.name}`);
});

test("a person makes, copies, replaces and removes a signing key (62.3)", async ({
	page,
}, testInfo) => {
	const name = `sign-${testInfo.project.name}`;
	await page.goto("/ui/p/github/");
	await expect(page.getByRole("tab", { name: "Accounts" })).toBeVisible();
	await connected(page, name);
	await page.getByRole("tab", { name: "Accounts" }).click();
	const row = page.locator("tr", { hasText: `github:${name}` });
	await expect(row).toBeVisible();
	await row.getByText("Signing key").click();
	await row.getByRole("button", { name: "Make a signing key" }).click();
	const field = row.getByLabel("Public key");
	await expect(field).toBeVisible();
	const first = await field.inputValue();
	expect(first).toMatch(/^ssh-ed25519 /);
	await expect(row.getByText(/GitHub → Settings/)).toBeVisible();
	await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
	await row.getByRole("button", { name: "Copy" }).click();
	await expect(row.getByText("Copied")).toBeVisible();

	await row.getByRole("button", { name: "Replace" }).click();
	const replaceDialog = page.getByRole("dialog");
	await replaceDialog.getByRole("button", { name: "Replace" }).click();
	await expect.poll(async () => field.inputValue()).not.toBe(first);
	const second = await field.inputValue();
	expect(second).toMatch(/^ssh-ed25519 /);

	await row.getByRole("button", { name: "Remove" }).click();
	const removeDialog = page.getByRole("dialog");
	await removeDialog.getByRole("button", { name: "Remove" }).click();
	await expect(row.getByRole("button", { name: "Make a signing key" })).toBeVisible();
});
