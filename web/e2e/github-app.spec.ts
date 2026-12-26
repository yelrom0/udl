import { readFileSync } from "node:fs";
import { expect, test } from "@playwright/test";

/**
 * 62.1: GitHub as an app of udl's own, made in the browser from GitHub's manifest, then its
 * repositories chosen from the fake GitHub's installations. Light and dark, wide and 360 px.
 */

function harness(): { url: string; controls: string } {
	const path = process.env.UDL_E2E_GITHUB;
	if (path === undefined) {
		throw new Error("the harness did not say where it wrote the fake GitHub's address");
	}
	return JSON.parse(readFileSync(path, "utf8")) as { url: string; controls: string };
}

interface Made {
	readonly name: string;
	readonly origin: string;
}

let made: Made | null = null;

test.afterEach(async ({ page }) => {
	const mine = made;
	made = null;
	if (mine === null) {
		return;
	}
	const headers = { "X-UDL-CSRF": "1", Origin: mine.origin };
	const gone = await page.request.delete(`/accounts/github:${mine.name}`, { headers });
	expect.soft([200, 204, 401, 404]).toContain(gone.status());
});

test("a person creates a GitHub App and chooses its repos (62.1)", async ({ page }, testInfo) => {
	test.setTimeout(120_000);
	const name = `app-${testInfo.project.name}`;
	const { url, controls } = harness();
	// (The account's API address is the fake GitHub's, as it is for the token accounts in the
	// harness: the page hides that file-only field, so the test adds it to the request.)
	await page.route("**/accounts", async (route) => {
		const request = route.request();
		if (request.method() !== "POST") {
			await route.continue();
			return;
		}
		const body = JSON.parse(request.postData() ?? "{}") as {
			options?: Record<string, unknown>;
		};
		body.options = { ...(body.options ?? {}), api_url: url };
		await route.continue({ postData: JSON.stringify(body) });
	});
	const formUrls: string[] = [];
	await page.route(`${url}/**`, async (route) => {
		const request = route.request();
		const path = new URL(request.url()).pathname;
		const isForm =
			path === "/settings/apps/new" ||
			/^\/organizations\/[A-Za-z0-9-]+\/settings\/apps\/new$/.test(path);
		if (request.method() !== "POST" || !isForm) {
			await route.continue();
			return;
		}
		formUrls.push(request.url());
		const state = new URL(request.url()).searchParams.get("state") ?? "";
		const form = new URLSearchParams(request.postData() ?? "");
		const manifest = JSON.parse(form.get("manifest") ?? "{}") as unknown;
		const made = await route.fetch({
			url: `${controls}/github/manifest`,
			method: "POST",
			headers: { "Content-Type": "application/json" },
			postData: JSON.stringify({ manifest }),
		});
		const { code } = (await made.json()) as { code: string };
		await route.fulfill({
			status: 302,
			headers: {
				Location: new URL(
					`/accounts/callback?code=${encodeURIComponent(code)}&state=${encodeURIComponent(state)}`,
					page.url(),
				).toString(),
			},
		});
	});

	await page.goto("/ui/p/github/");
	made = { name, origin: new URL(page.url()).origin };
	await page.getByRole("tab", { name: "Accounts" }).click();
	await page.getByLabel("Name", { exact: true }).fill(name);
	await page.getByLabel("How").selectOption("app");
	await expect(page.getByLabel("For whom")).toBeVisible();
	await page.getByLabel("App name").fill(`udl-${testInfo.project.name}`);
	await expect(page.getByLabel("May change workflow files")).toBeChecked();
	await page.getByRole("button", { name: "Create an app for udl" }).click();
	await page.getByRole("button", { name: "Continue to GitHub" }).click();
	await page.waitForURL(/\/ui\/w\/default\/accounts/);
	expect(formUrls).toHaveLength(1);
	expect(new URL(formUrls[0]).origin).toBe(url);
	expect(new URL(formUrls[0]).pathname).toBe("/settings/apps/new");

	const installed = await page.request.post(`${controls}/github/install`, {
		data: { account: "acme", repos: ["acme/widgets"] },
	});
	expect(installed.ok()).toBe(true);

	await page.goto("/ui/p/github/");
	await page.getByRole("tab", { name: "Accounts" }).click();
	const row = page.locator("tr", { hasText: `github:${name}` });
	await expect(row).toBeVisible();
	await expect(row.getByRole("link", { name: "Install the app on GitHub" })).toBeVisible();
	await row.getByRole("button", { name: "Choose the repos" }).click();
	await page.getByRole("checkbox", { name: "acme/widgets" }).check();
	await page.getByRole("button", { name: "Save the repos" }).click();
	await expect(page.getByRole("button", { name: "Save the repos" })).toBeHidden();

	// (What was saved is on the account, read through udl's own API.)
	await expect
		.poll(async () => {
			const answer = await page.request.get(`/accounts/github:${name}`);
			if (!answer.ok()) return null;
			const body = (await answer.json()) as { options?: { repos?: string[] } };
			return body.options?.repos ?? null;
		})
		.toEqual(["acme/widgets"]);

	// (The page works on a phone too.)
	await page.setViewportSize({ width: 360, height: 800 });
	await page.reload();
	await page.getByRole("tab", { name: "Accounts" }).click();
	const phoneRow = page.locator("tr", { hasText: `github:${name}` });
	await expect(phoneRow.getByRole("button", { name: "Choose the repos" })).toBeVisible();
	await expect(phoneRow.getByRole("button", { name: "Disconnect" })).toBeVisible();
});
