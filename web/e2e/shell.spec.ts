import { expect, test } from "@playwright/test";
import { API_KEY, gotoWorkspace, SIGNED_OUT } from "./helpers";

// The card's own check: `/ui/` loads in both themes, from the build `make web` makes (which
// `make e2e` runs first). The browser is signed in by `auth.setup.ts`.
test("the shell loads", async ({ page }) => {
	await gotoWorkspace(page, "/ui/");

	await expect(page.getByRole("link", { name: "udl", exact: true })).toBeVisible();
	await expect(page.locator("html")).toHaveAttribute("data-theme", /light|dark/);
});

// 18.6: the page follows udl's events stream, in a real browser.
test("the page is live", async ({ page }) => {
	await gotoWorkspace(page, "/ui/");

	await expect(
		page.getByText("udl is telling the page what happens, as it happens."),
	).toBeVisible();
});

// 18.6's "done when": something udl does shows up on the page, live — an event udl stores,
// sent from outside the browser, appears in the page's list without a reload.
test("an event shows up live", async ({ page }) => {
	await gotoWorkspace(page, "/ui/");
	await expect(
		page.getByText("udl is telling the page what happens, as it happens."),
	).toBeVisible();

	const answer = await page.request.post("/events", {
		// (A write with the session's cookie needs the CSRF header and the page's own origin:
		// 18.4's rules, and Playwright's request is not the page.)
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: { type: "custom.hello", data: { subject: "The page is watching" } },
	});

	expect(answer.ok()).toBe(true);
	// (Once: the stream sends it when it is stored and when it is dispatched, and the timeline
	// keeps the event, not the notices about it — with automations on.)
	await expect(page.getByText("The page is watching")).toHaveCount(1);
});

// What the harness is for today: a real `udl serve`, answering a browser.
test("the server answers the API", async ({ page }) => {
	const answer = await page.request.get("/docs");

	expect(answer.ok()).toBe(true);
});

// 29.17: a browser is paired once by a one-time link, and stays paired across a restart.
test.describe("a browser pairs itself", () => {
	test.use({ storageState: SIGNED_OUT });

	test("pairs by a link, lands on the dashboard, and is still paired after a restart", async ({
		page,
		request,
	}) => {
		const answer = await request.post("/web/pairing", {
			headers: { "X-API-Key": API_KEY },
			data: {},
		});
		expect(answer.status()).toBe(200);
		const { links } = (await answer.json()) as { links: string[] };
		const [link] = links;
		expect(link).toBeTruthy();
		if (link === undefined) {
			return;
		}

		await gotoWorkspace(page, link);
		await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
		expect(page.url()).not.toContain("#");

		const controls = process.env.UDL_E2E_CONTROLS;
		expect(controls).toBeTruthy();
		const restarted = await fetch(`http://127.0.0.1:${controls}/restart`, { method: "POST" });
		expect(restarted.status).toBe(204);
		await expect
			.poll(async () => (await page.request.get("/docs")).ok(), { timeout: 120_000 })
			.toBe(true);

		await page.reload();
		await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	});
});
