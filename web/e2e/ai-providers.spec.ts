import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 17.9a's leg of 29.9's Done when: an OpenRouter provider, its key given as an `op://` reference,
 * set **from the web alone** — the page udl generates for its own plugins, typed into — and read
 * back as set up. udl keeps the reference (the key is read from 1Password when it is used, and
 * never kept), so the answer says where it is and never what it is.
 *
 * (The provider's own health is asked when the list is drawn: nothing answers at the url this
 * test gives it, so the row says it cannot be asked — which is the truth here, and not the
 * test's subject.)
 */

test.use({ storageState: SIGNED_IN });

/** The provider this run made, so it is undone even when a leg fails (a leftover provider would
 * answer for the specs after it, and the failure that left it is the one worth reading). */
const NAME = "e2e-openrouter";
const REFERENCE = "op://e2e/OpenRouter/api_key";
let made = false;

// (Soft, so the cleanup never hides the first error.)
test.afterEach(async ({ page }) => {
	if (!made) {
		return;
	}
	made = false;
	const headers = { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin };
	const forgotten = await page.request.delete(`/ai/providers/${NAME}`, { headers });
	expect.soft(forgotten.ok(), `delete provider answered ${forgotten.status()}`).toBe(true);
});

/** A read-back: udl's own answer, which is all this test asks of the API. */
async function read(page: Page, path: string): Promise<Record<string, unknown>> {
	const answer = await page.request.get(path);
	expect(answer.ok(), `${path} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return (await answer.json()) as Record<string, unknown>;
}

/** One of the generated page's operation cards, by its title. */
function card(page: Page, title: string) {
	return page.locator("article").filter({ has: page.getByRole("heading", { name: title }) });
}

test("an OpenRouter provider is set from the web, its key by reference, and never drawn back", async ({
	page,
}) => {
	await gotoWorkspace(page, "/ui/p/udl/");
	await page.getByRole("tab", { name: "operations" }).click();

	// (Its group is the AI providers', and its card is the one that adds one.)
	const section = page.locator("section").filter({ hasText: "Add or change an AI provider" });
	await expect(section.locator("> h3")).toHaveText("AI providers");
	const add = card(page, "Add or change an AI provider");

	await add.getByLabel(/^Name/).fill(NAME);
	await add.getByLabel(/^Provider/).fill("openrouter");
	// (Its options are its plugin's: where it is.)
	await add.getByLabel(/^Options/).fill('{"url": "http://127.0.0.1:9/api/v1"}');
	// (Its key is its own field, a password box: an `op://` reference, which udl reads from
	// 1Password when it is used and never keeps.)
	const key = add.getByLabel(/^API key/);
	await expect(key).toHaveAttribute("type", "password");
	await key.fill(REFERENCE);
	await add.getByLabel(/^Default model/).fill("deepseek/deepseek-chat");
	await add.getByRole("button", { name: "Run" }).click();

	// (Polled: the row lands when udl has it, not on the click.)
	const mine = async (): Promise<Record<string, unknown> | undefined> => {
		const listed = await read(page, "/ai/providers");
		return (listed.providers as readonly Record<string, unknown>[]).find(
			(one) => one.name === NAME,
		);
	};
	await expect.poll(mine, { timeout: 30_000 }).toBeDefined();
	made = true;

	const found = await mine();
	expect(found?.plugin).toBe("openrouter");
	expect(found?.default_model).toBe("deepseek/deepseek-chat");
	// (The record holds where the key is, never the key — not even the reference's text, which is
	// what the store holds for it.)
	const options = found?.options as Record<string, unknown>;
	expect(options.api_key).toEqual({ secret: `ai/providers/${NAME}/api_key` });
	expect(JSON.stringify(found)).not.toContain(REFERENCE);

	// (And udl never draws it back: the list, asked again, shows the provider and not the key.
	// The form keeps what was typed in it — that is the person's own input, not udl's answer.)
	const list = card(page, "List the AI providers");
	await list.getByRole("button", { name: "Refresh" }).click();
	await expect(list).toContainText(NAME);
	await expect(list).not.toContainText(REFERENCE);
	expect(page.url()).not.toContain(REFERENCE);
});
