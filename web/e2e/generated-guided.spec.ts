import { expect, test } from "@playwright/test";
import { gotoWorkspace } from "./helpers";

/**
 * 24.8's proof: a UI plugin guides the page udl generates for another plugin. The shadcn example
 * (18.10) draws one of the fake's operation results with its own components (24.7's `resultViews`),
 * and everything it does not touch on that page — the settings form, the accounts, the destructive
 * operation and its confirm field — stays generated.
 *
 * The template plugin (18.10) guides the same page too: it hides `fake_ping` and draws
 * `fake_count_things`, which `generated.spec.ts` covers.
 */

test("a UI plugin draws one result, and the rest of the page stays generated", async ({
	page,
}, info) => {
	// (The two projects share one server and its database: each connects an account of its own.)
	const name = `guided-${info.project.name}`;
	await gotoWorkspace(page, "/ui/p/fake/");
	await expect(page.getByRole("heading", { level: 2, name: "Fake" })).toBeVisible();

	// -- an account, connected with tokens ------------------------------------------------
	await page.getByRole("tab", { name: "accounts" }).click();
	await page.getByRole("textbox", { name: "Name", exact: true }).fill(name);
	await page.getByRole("checkbox", { name: "write", exact: true }).check();
	// (29.9: udl says which tokens an account takes, so the form draws their own fields —
	// labelled from the schema — rather than a name and a value typed by hand.)
	await page.getByLabel(/Api Key/).fill("e2e-fake-key");
	await page.getByRole("button", { name: "Connect", exact: true }).click();
	await expect(page.getByText(`fake:${name}`)).toBeVisible();

	// -- the guided result: shadcn's card, not udl's table --------------------------------
	await page.getByRole("tab", { name: "operations" }).click();
	const list = page.locator("article", { hasText: "List the things" });
	await list.getByRole("textbox", { name: /^Account/ }).fill(JSON.stringify(`fake:${name}`));
	// (A list runs once as the page opens, with no account: with the other theme's account there
	// too, that read is refused as ambiguous, and on a busy server it can still be running when
	// Refresh is pressed. So wait for the read that names this account — not the first one — and
	// then give the drawing the time another plugin's bundle takes to load the first time.)
	const listed = page.waitForResponse(
		(answer) =>
			answer.url().includes("list_things") &&
			answer.request().method() === "POST" &&
			(answer.request().postData() ?? "").includes(`fake:${name}`),
	);
	await list.getByRole("button", { name: "Refresh" }).click();
	const answer = await listed;
	expect(answer.ok(), `list_things: ${answer.status()} ${await answer.text()}`).toBe(true);

	await expect(list.locator("[data-testid='shadcn-list']")).toBeVisible({ timeout: 15_000 });
	await expect(list.getByText("The first thing")).toBeVisible();
	await expect(list.getByText("Drawn by shadcn/ui, not by udl.")).toBeVisible();
	// (udl's own drawing of a list is its table: it is not there.)
	await expect(list.locator("table")).toHaveCount(0);

	// -- the rest of the page: still udl's ------------------------------------------------
	const deleteCard = page.locator("article", { hasText: "Delete a thing" });
	await expect(deleteCard.getByRole("textbox", { name: "Confirm", exact: true })).toBeVisible();
	await expect(deleteCard.getByRole("button", { name: "Run" })).toBeDisabled();

	// (And the other plugin that guides this page still does: the template draws the count.)
	const countCard = page.locator("article", { hasText: "Count the things" });
	await countCard.getByRole("textbox", { name: /^account/i }).fill(`fake:${name}`);
	await countCard.getByRole("button", { name: "Refresh" }).click();
	await expect(countCard.getByText("Count the things, drawn by this plugin")).toBeVisible();
});

test("a list's fields keep what is typed on their first frame", async ({ page }, info) => {
	const name = `frame-${info.project.name}`;
	await gotoWorkspace(page, "/ui/p/fake/");
	await expect(page.getByRole("heading", { level: 2, name: "Fake" })).toBeVisible();
	await page.getByRole("tab", { name: "accounts" }).click();
	await page.getByRole("textbox", { name: "Name", exact: true }).fill(name);
	await page.getByRole("checkbox", { name: "write", exact: true }).check();
	await page.getByLabel(/Api Key/).fill("e2e-fake-key");
	await page.getByRole("button", { name: "Connect", exact: true }).click();
	await expect(page.getByText(`fake:${name}`)).toBeVisible();

	// (Hold the run-on-open's answer back so its busy state lasts long enough to see.)
	await page.route("**/list_things", async (route) => {
		await new Promise((done) => setTimeout(done, 500));
		await route.continue();
	});
	// (Open the operations tab and do fill's focus/select as soon as the box is drawn, before
	// the list's run-on-open effect has run. On the old code the box was enabled then, so this
	// selects it; the effect then disables it and insertText goes nowhere.)
	const started = await page.evaluate(async () => {
		const tab = [...document.querySelectorAll('[role="tab"]')].find(
			(one) => one.textContent?.trim() === "operations",
		);
		if (!(tab instanceof HTMLElement)) throw new Error("no operations tab");
		const found = await new Promise<boolean>((resolve, reject) => {
			const look = (): boolean | null => {
				const article = [...document.querySelectorAll("article")].find((one) =>
					one.textContent?.includes("List the things"),
				);
				const box = article?.querySelector("textarea");
				if (!(box instanceof HTMLTextAreaElement)) return null;
				if (box.disabled) return false;
				box.focus();
				box.select();
				return true;
			};
			const observer = new MutationObserver(() => {
				const answer = look();
				if (answer === null) return;
				observer.disconnect();
				resolve(answer);
			});
			observer.observe(document.body, { childList: true, subtree: true });
			tab.click();
			setTimeout(() => {
				const answer = look();
				if (answer === null) {
					observer.disconnect();
					reject(new Error("no account box"));
				}
			}, 100);
		});
		return found;
	});

	const list = page.locator("article", { hasText: "List the things" });
	const box = list.getByRole("textbox", { name: /^Account/ });
	if (!started) {
		await expect(box).toBeEnabled();
		await box.evaluate((one) => {
			const box = one as HTMLTextAreaElement;
			box.focus();
			box.select();
		});
	} else {
		await expect(box).toBeDisabled();
	}
	await page.keyboard.insertText(JSON.stringify(`fake:${name}`));
	await expect(box).toBeEnabled();
	await expect(box).toHaveValue(JSON.stringify(`fake:${name}`));

	const listed = page.waitForResponse(
		(answer) =>
			answer.url().includes("list_things") &&
			(answer.request().postData() ?? "").includes(`fake:${name}`),
	);
	await list.getByRole("button", { name: "Refresh" }).click();
	const answer = await listed;
	expect(answer.ok(), `list_things: ${answer.status()} ${await answer.text()}`).toBe(true);
});
