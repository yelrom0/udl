import { type Browser, expect, type Page, test } from "@playwright/test";
import {
	API_KEY,
	acceptPasswordInvite,
	gotoWorkspace,
	hub,
	SIGNED_OUT,
	seedProject,
	unique,
} from "./helpers";

/**
 * 45.55's "Done when", with two people on a real hub: what is asked of one person, or of a group,
 * is on their pages and icons and on nobody else's, it arrives and leaves without a reload, and a
 * group's to-do is gone for all of it once one of them has done it.
 */

test.use({ storageState: SIGNED_OUT });

const OWNER = { "Content-Type": "application/json", "X-API-Key": API_KEY };

/** Call udl as the hub's owner, as an agent or a script would. */
async function call(method: string, path: string, body: object): Promise<{ key: string }> {
	const answer = await fetch(`${hub().url}${path}`, {
		method,
		headers: OWNER,
		body: JSON.stringify(body),
	});
	const text = await answer.text();
	expect(answer.ok, `${path} answered ${answer.status}: ${text}`).toBe(true);
	return JSON.parse(text === "" ? "{}" : text) as { key: string };
}

/** The header's icon for what is asked, or to be done, and the number it says. */
const icon = (page: Page, what: "questions" | "to-dos") =>
	page.getByRole("button", {
		name:
			what === "questions"
				? /^(\d+ questions?|No questions?) /
				: /^(\d+ things?|Nothing) for you to do$/,
	});

async function counts(page: Page, what: "questions" | "to-dos", expected: number): Promise<void> {
	await expect
		.poll(
			async () => {
				const label = (await icon(page, what).getAttribute("aria-label")) ?? "";
				return Number(label.match(/^(\d+)/)?.[1] ?? 0);
			},
			{ timeout: 15_000 },
		)
		.toBe(expected);
}

/** Somebody else, in a browser of their own. */
async function join(browser: Browser, handle: string, width: number): Promise<Page> {
	const context = await browser.newContext({
		storageState: SIGNED_OUT,
		viewport: { width, height: 900 },
	});
	const page = await context.newPage();
	await acceptPasswordInvite(page, handle, "correct horse battery staple");
	return page;
}

test("what is asked of a person or a group is theirs alone, and arrives and leaves live", async ({
	browser,
	page: nobody,
}, testInfo) => {
	test.setTimeout(150_000);
	const { url } = hub();
	const kimName = unique("kim");
	const leeName = unique("lee");
	const kim = await join(browser, kimName, 1280);
	const lee = await join(browser, leeName, 1280);
	const project = unique(`asked${testInfo.project.name}`);
	// (Through a page that is signed in as nobody: it writes with the owner's key.)
	await seedProject(nobody, url, "default", project, "1", "Tracker", "Work");
	const floor = unique("floor");
	await call("PUT", `/groups/${floor}`, {});
	for (const handle of [kimName, leeName]) {
		await call("POST", `/groups/${floor}/members`, { member: `user:${handle}` });
	}

	try {
		for (const page of [kim, lee]) {
			await gotoWorkspace(page, `${url}/ui/p/orch/questions?project=${project}`);
			await expect(page.getByText("Nothing is being asked.")).toBeVisible();
		}

		// One person's question: on their open page and icon at once, and not on the other's.
		const asked = await call("POST", "/plugins/orch/ask", {
			project,
			task: "1.1",
			title: "Which floor, Kim?",
			text: "",
			options: ["First", "Second"],
			blocking: true,
			to: `user:${kimName}`,
		});
		await expect(kim.getByRole("region", { name: "Blocking" })).toContainText("for you");
		await counts(kim, "questions", 1);
		await counts(lee, "questions", 0);
		await lee.getByRole("button", { name: "All" }).click();
		await expect(lee.getByText("Which floor, Kim?")).toHaveCount(0);
		await kim.screenshot({ path: testInfo.outputPath("asked-of-kim.png"), fullPage: true });

		// Neither its address nor the task it blocks tells the other what it says.
		await gotoWorkspace(lee, `${url}/ui/p/orch/questions/${asked.key}?project=${project}`);
		await expect(lee.getByRole("alert")).toContainText("There is no question");
		await gotoWorkspace(lee, `${url}/ui/p/orch/tasks/1.1?project=${project}`);
		await expect(lee.getByLabel("Waiting on")).toHaveText("Waiting on a question to somebody else");
		await expect(lee.getByText("Which floor, Kim?")).toHaveCount(0);

		// Kim has no right to answer questions in general: this one is theirs.
		await kim.getByRole("button", { name: "Second" }).click();
		await counts(kim, "questions", 0);

		// A group's to-do is for both, until one of them has done it.
		for (const page of [kim, lee]) {
			await gotoWorkspace(page, `${url}/ui/p/orch/actions?project=${project}`);
			await counts(page, "to-dos", 0);
		}
		const made = await call("POST", "/plugins/orch/set_action", {
			project,
			title: "Open the floor",
			assignee: `group:${floor}`,
		});
		for (const page of [kim, lee]) {
			await expect(page.locator(`#${made.key}`)).toContainText(`for group ${floor}`);
			await counts(page, "to-dos", 1);
		}
		const row = lee.locator(`#${made.key}`);
		await row.getByLabel(`Result for ${made.key}`).fill("It is open.");
		await row.getByRole("button", { name: "Done" }).click();
		await expect(kim.locator(`#${made.key}`)).toHaveCount(0, { timeout: 15_000 });
		await counts(kim, "to-dos", 0);
		await counts(lee, "to-dos", 0);
	} finally {
		await call("POST", "/plugins/orch/delete_project", { name: project });
		await kim.context().close();
		await lee.context().close();
	}
});
