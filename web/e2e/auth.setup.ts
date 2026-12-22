/**
 * The e2e run's one pairing: a one-time link from the API is opened in the browser, which
 * redeems it for a session cookie; Playwright keeps that cookie and gives it to every test's
 * browser. A session lives in the database, so a test that restarts udl (29.10's story does)
 * stays signed in, and this file needs no rewriting.
 */

import { expect, test as setup } from "@playwright/test";
import { API_KEY, SIGNED_IN } from "./helpers";

setup("pair a browser", async ({ page, request }) => {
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

	await page.goto(link);
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
	await page.context().storageState({ path: SIGNED_IN });
});
