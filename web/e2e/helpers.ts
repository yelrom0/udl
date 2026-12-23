import { expect, type Page } from "@playwright/test";

/** The API key `tests/support/e2e.py` gives the server (its `API_KEY`). */
export const API_KEY = "e2e-key";

/** Where `auth.setup.ts` puts the signed-in browser's cookie. */
export const SIGNED_IN = "playwright/.auth/user.json";

/** No session at all (a browser that has not signed in). */
export const SIGNED_OUT = { cookies: [], origins: [] };

/** Sign in the way a user does: the key, behind "Use the API key instead" on the login page. */
export async function signIn(page: Page): Promise<void> {
	await page.goto("/ui/login");
	await page.getByRole("button", { name: "Use the API key instead" }).click();
	await page.getByLabel("API key").fill(API_KEY);
	await page.getByRole("button", { name: "Sign in" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
}

/** What the inbox answers that the nav's and the bell's tests count. */
export type InboxAnswer = {
	questions?: { key?: string; state: string }[];
	actions?: { when: string }[];
	merge?: { ready?: unknown[] };
};

/** The inbox answer for the page the browser is on, asked by the test itself so that it can
 * never read the answer of the page it just left. */
export async function inbox(page: Page): Promise<InboxAnswer> {
	const response = await page.request.post("/plugins/orch/inbox", {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: {},
	});
	expect(response.ok(), `inbox answered ${response.status()}: ${await response.text()}`).toBe(true);
	return (await response.json()) as InboxAnswer;
}

/** A held inbox: `held` resolves once a request is held, and `release` lets it go on. */
export type HeldInbox = { held: Promise<void>; release: () => void };

/** Holds every inbox answer the browser asks for until `release` is called (after the test has
 * read the new page's own answer), so that a test which waits for the page it left cannot pass
 * on the old page's answer. `held` resolves once a request has been held. */
export async function holdInbox(page: Page): Promise<HeldInbox> {
	let release = () => {};
	const released = new Promise<void>((resolve) => {
		release = resolve;
	});
	let markHeld = () => {};
	const held = new Promise<void>((resolve) => {
		markHeld = resolve;
	});
	let first = true;
	await page.route("**/plugins/orch/inbox", async (route) => {
		if (first) {
			first = false;
			markHeld();
		}
		await released;
		await route.continue().catch(() => {});
	});
	return { held, release };
}
