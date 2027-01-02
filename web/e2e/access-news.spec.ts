import { type Browser, expect, type Page, test } from "@playwright/test";
import {
	API_KEY,
	acceptPasswordInvite,
	gotoWorkspace,
	hub,
	SIGNED_OUT,
	section,
	unique,
} from "./helpers";

/**
 * 45.46's "Done when", on a real hub with a real person: another device signs in and an owner
 * changes the person's role. The header's shield says both, "Not you?" lands on the sign-ins, and
 * "Mark as read" makes the icon go for good. In both themes (the config's projects).
 */

test.use({ storageState: SIGNED_OUT });

const TITLE = "News about your access";

/** Sign a second browser in through this one, as a person does with the code it shows. */
async function signInAnotherDevice(page: Page, browser: Browser, url: string): Promise<void> {
	const context = await browser.newContext();
	try {
		const waiting = await context.newPage();
		await gotoWorkspace(waiting, `${url}/ui/login`);
		const started = waiting.waitForResponse(
			(response) =>
				response.url().includes("/auth/device/start") && response.request().method() === "POST",
		);
		await waiting.getByRole("button", { name: "Sign in with another device" }).click();
		const { code } = (await (await started).json()) as { code: string };
		await gotoWorkspace(page, `${url}/ui/another-device`);
		await page.getByLabel("Code shown on the other device").fill(code);
		await page.getByRole("button", { name: "Continue" }).click();
		await page.getByRole("button", { name: "Approve sign-in" }).click();
		await expect(page.getByText("is now signed in.")).toBeVisible();
		await expect(waiting.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible({
			timeout: 15_000,
		});
	} finally {
		await context.close();
	}
}

async function changeRole(url: string, handle: string, role: string): Promise<void> {
	const changed = await fetch(`${url}/hub/members/${handle}`, {
		method: "PUT",
		headers: { "Content-Type": "application/json", "X-API-Key": API_KEY },
		body: JSON.stringify({ workspace: "default", role }),
	});
	expect(changed.status, await changed.text()).toBe(200);
}

for (const width of [1280, 360]) {
	test(`the shield says what changed, leads to the sign-ins and goes once read, at ${width} px`, async ({
		browser,
		page,
	}, testInfo) => {
		test.setTimeout(90_000);
		const { url } = hub();
		await page.setViewportSize({ width, height: width === 360 ? 800 : 900 });
		const handle = unique(`news${width}`);
		await acceptPasswordInvite(page, handle, "correct horse battery staple");
		const shield = page.getByRole("button", { name: new RegExp(`^${TITLE}`) });
		await expect(page.getByRole("button", { name: /notification/ })).toBeVisible();
		await expect(shield).toHaveCount(0);

		await signInAnotherDevice(page, browser, url);
		await changeRole(url, handle, "admin");
		await gotoWorkspace(page, `${url}/ui/`);
		await expect(shield).toHaveAccessibleName(`${TITLE}, 2 unread`);

		// The pop-out names each entry, newest first, and doesn't leave the page.
		const before = page.url();
		await shield.click();
		const popout = page.getByRole("dialog", { name: TITLE });
		await expect(popout).toContainText("Nothing to do if you recognise these.");
		const entries = popout.getByRole("listitem");
		await expect(entries).toHaveCount(2);
		await expect(entries.nth(0)).toContainText("Your role in a workspace changed: default");
		await expect(entries.nth(1)).toContainText("Another device was signed in to your account");
		await expect(entries.nth(1)).toContainText("With Chrome on Linux");
		expect(page.url()).toBe(before);
		const box = await popout.boundingBox();
		expect(box).not.toBeNull();
		if (box !== null) {
			expect(box.x).toBeGreaterThanOrEqual(0);
			expect(box.x + box.width).toBeLessThanOrEqual(width);
			if (width === 360) {
				expect(box.width).toBeGreaterThan(320);
			}
		}
		await page.screenshot({ path: testInfo.outputPath(`access-news-${width}.png`) });

		// "Not you?" lands on the sign-ins, where that one can be ended.
		await popout.getByRole("link", { name: /^Not you\?/ }).click();
		await expect(page).toHaveURL(/\/account#sessions$/);
		const sessions = section(page, "Sessions");
		await expect(sessions).toBeInViewport();
		await expect(sessions.getByText("signed in with another device")).toBeVisible();

		// Read once, it goes, and it stays away.
		await shield.click();
		await popout.getByRole("button", { name: "Mark as read" }).click();
		await expect(shield).toHaveCount(0);
		await page.reload();
		await expect(page.getByRole("button", { name: /notification/ })).toBeVisible();
		await expect(section(page, TITLE)).toContainText("Your role in a workspace changed: default");
		await expect(shield).toHaveCount(0);
	});
}
