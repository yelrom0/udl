import { expect, type Page, test } from "@playwright/test";
import { acceptPasswordInvite, gotoWorkspace, hub, SIGNED_OUT, signOut, unique } from "./helpers";

/**
 * 45.9: each person chooses the page they start on after signing in, and it follows them to a
 * second browser. The choice is kept in udl per account, so two people on one hub land on
 * their own pages, in both themes (the config's projects).
 */

test.use({ storageState: SIGNED_OUT });

async function signInPerson(
	page: Page,
	url: string,
	handle: string,
	password: string,
	code: string,
	heading: string,
): Promise<void> {
	await gotoWorkspace(page, `${url}/ui/login`);
	await page.getByLabel("Handle or email").fill(handle);
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code or recovery code").fill(code);
	await page.getByRole("button", { name: "Sign in", exact: true }).click();
	await expect(page.getByRole("heading", { level: 1, name: heading })).toBeVisible();
}

async function chooseStartPage(page: Page, to: string): Promise<void> {
	const saved = page.waitForResponse(
		(response) =>
			response.url().includes("/session/preferences/start_page") &&
			response.request().method() === "PUT",
	);
	await page.getByLabel("Start page").selectOption(to);
	expect((await saved).ok()).toBe(true);
	await expect(page.getByLabel("Start page")).toHaveValue(to);
}

test("two people choose different start pages, each lands on their own, also in a second browser", async ({
	page,
	browser,
}) => {
	const { url } = hub();
	const password = "correct horse battery";
	const handleA = unique("aastart");
	const handleB = unique("bbstart");
	const codesA = await acceptPasswordInvite(page, handleA, password);
	await chooseStartPage(page, "/events");
	await signOut(page);
	await signInPerson(page, url, handleA, password, codesA[0] ?? "", "Events");

	await signOut(page);
	const codesB = await acceptPasswordInvite(page, handleB, password);
	await chooseStartPage(page, "/downloads");
	await signOut(page);
	await signInPerson(page, url, handleB, password, codesB[0] ?? "", "Downloads");

	await signOut(page);
	const second = await browser.newContext({ storageState: SIGNED_OUT });
	try {
		const other = await second.newPage();
		await signInPerson(other, url, handleA, password, codesA[1] ?? "", "Events");
		await signOut(other);
		await signInPerson(other, url, handleB, password, codesB[1] ?? "", "Downloads");
	} finally {
		await second.close();
	}
});
