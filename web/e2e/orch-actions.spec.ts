import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 45.20's proof, in a real browser: a to-do is readable and followable. The inbox's key leads to
 * its row on the To action page, its text is drawn as markdown, its command can be copied, and
 * it is finished with a result. Both themes run against one udl, so each test opens its own
 * to-do; on a phone width a long command scrolls inside its block, not the page.
 */

/** A write from outside the page: the session's cookie, the CSRF header and the page's origin. */
async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

/** The command in the to-do's code block: long enough to overflow a phone if it were not contained. */
const COMMAND =
	"udl --hub tracker-read --workspace default --project udl orch tasks show 45.20 --long-option=the-whole-command";

const TEXT = [
	"1. Run the check:",
	"",
	`   \`\`\`\n   ${COMMAND}\n   \`\`\``,
	"",
	"2. Look at the result.",
	"",
	"[the task](https://github.com/yelrom0/udl/issues/45)",
].join("\n");

let openedKey = "";
let finished = false;

test.afterEach(async ({ page }) => {
	if (openedKey !== "" && !finished) {
		await call(page, "drop_action", { project: "udl", key: openedKey }).catch(() => {});
	}
	openedKey = "";
	finished = false;
});

test("a to-do can be read, copied and finished from the header's To action (45.20)", async ({
	page,
}, testInfo) => {
	await page.context().grantPermissions(["clipboard-read", "clipboard-write"]);
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });
	const made = (await call(page, "set_action", {
		project: "udl",
		title: `Read the command (${testInfo.project.name})`,
		text: TEXT,
		when: "now",
	})) as { key?: string };
	const key = made.key ?? "";
	expect(key, "the to-do has a key").toBeTruthy();
	openedKey = key;

	await gotoWorkspace(page, "/ui/p/orch/inbox");
	await page.getByRole("button", { name: /^\d+ things? for you to do$/ }).click();
	const link = page.getByRole("link", { name: new RegExp(`^${key} `) });
	await expect(link).toBeVisible();
	await expect(link).toHaveAttribute("href", new RegExp(`/p/orch/actions(\\?.*)?#${key}$`));
	await link.click();

	await expect(page).toHaveURL(new RegExp(`/p/orch/actions(\\?.*)?#${key}$`));
	const row = page.locator(`#${key}`);
	await expect(row).toBeVisible();
	await expect(row.getByRole("listitem")).toHaveCount(2);
	await expect(row.getByRole("link", { name: "the task" })).toHaveAttribute(
		"href",
		"https://github.com/yelrom0/udl/issues/45",
	);

	const shots = process.env.UDL_E2E_SHOTS?.trim();
	if (shots) {
		mkdirSync(shots, { recursive: true });
		const theme =
			(await page.evaluate(() => document.documentElement.getAttribute("data-theme"))) ??
			testInfo.project.name;
		await page.setViewportSize({ width: 1280, height: 900 });
		await page.screenshot({
			path: `${shots}/45.17-final-actions-1280-${theme}.png`,
			fullPage: true,
		});
		await page.setViewportSize({ width: 360, height: 800 });
		await page.goto(page.url());
		await expect(row).toBeVisible();
		await page.screenshot({
			path: `${shots}/45.17-final-actions-360-${theme}.png`,
			fullPage: true,
		});
	}

	// (A phone's width: the long command scrolls inside its block, not the page. The docked menu
	// slides away first, and the page is wider than the window while it does.)
	await page.setViewportSize({ width: 360, height: 800 });
	await expect
		.poll(() => page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth))
		.toBe(true);

	await row.getByRole("button", { name: "Copy code block" }).click();
	await expect(row.getByRole("button", { name: "Copied" })).toBeVisible();
	expect(await page.evaluate(() => navigator.clipboard.readText())).toBe(`${COMMAND}\n`);

	await row.getByLabel(`Result for ${key}`).fill("Done by hand");
	await row.getByRole("button", { name: "Done" }).click();
	await expect(page.locator(`#${key}`)).toHaveCount(0, { timeout: 15_000 });
	finished = true;

	// (The page takes the to-do away before udl has stored it, so its result may come a moment
	// later.)
	await expect
		.poll(async () => {
			const done = (await call(page, "list_actions", {
				project: "udl",
				state: "done",
			})) as { actions?: { key: string; result?: string | null }[] };
			return (done.actions ?? []).find((one) => one.key === key)?.result;
		})
		.toBe("Done by hand");
});
