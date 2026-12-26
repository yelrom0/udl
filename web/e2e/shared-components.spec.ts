import { mkdirSync } from "node:fs";
import { expect, type Locator, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 45.31: the shared components' styles are in both style sheets — the shell's own DOM and an
 * orchestrator page's shadow root — so each is drawn where it really stands (no copied markup)
 * and pictured, in both themes.
 */

const SHOTS = process.env.UDL_E2E_SHOTS ?? "/tmp/opencode";

async function call(page: Page, name: string, body: unknown): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

/** Wait until every animation inside `locator` (its fade-in too) has finished. */
async function settle(locator: Locator): Promise<void> {
	await locator.evaluate(async (element) => {
		await Promise.all(
			element.getAnimations({ subtree: true }).map((animation) => animation.finished.catch(() => {})),
		);
	});
}

async function picture(
	page: Page,
	testInfo: { readonly project: { readonly name: string } },
	name: string,
): Promise<void> {
	mkdirSync(SHOTS, { recursive: true });
	await page.screenshot({
		path: `${SHOTS}/45.31-${testInfo.project.name}-shared-${name}.png`,
		fullPage: false,
	});
}

async function waitForOrch(page: Page): Promise<void> {
	await expect
		.poll(
			async () =>
				page
					.locator(".udl-plugin-slot")
					.first()
					.evaluate((host) => host.shadowRoot?.querySelector(".udl-plugin-content") !== null),
			{ timeout: 15_000 },
		)
		.toBe(true);
}

test.use({ storageState: SIGNED_IN });

const guardName = (project: string): string => `shared-gate-${project}`;
const chatsMade = new WeakMap<Page, string>();

test.afterEach(async ({ page }, testInfo) => {
	const headers = { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin };
	await page.request.post("/plugins/orch/remove_guard", {
		data: { project: "udl", name: guardName(testInfo.project.name) },
		headers,
	});
	const chat = chatsMade.get(page);
	chatsMade.delete(page);
	if (chat !== undefined) {
		await page.request.post("/plugins/orch/chat_delete", {
			data: { chat },
			headers,
		});
	}
});

test("the shared components draw where they really stand, in light and dark (45.31)", async ({
	page,
}, testInfo) => {
	await page.setViewportSize({ width: 1280, height: 900 });
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });

	// (A confirm dialog, from an orchestrator page: its own Remove goes through the shell's.)
	const gate = guardName(testInfo.project.name);
	await call(page, "set_guard", {
		project: "udl",
		name: gate,
		guard: { command: ["make", "check"] },
	});
	await gotoWorkspace(page, "/ui/p/orch/guards?project=udl");
	await waitForOrch(page);
	const remove = page.locator(`.udl-plugin-slot button[aria-label="Remove ${gate}"]`);
	await expect(remove).toBeVisible();
	await remove.click();
	const dialog = page.locator("dialog[open]");
	await expect(dialog).toBeVisible();
	await settle(dialog);
	await expect(dialog).toHaveCSS("opacity", "1");
	await expect(dialog).toHaveCSS("display", "grid");
	expect(
		await dialog
			.locator(".modal-box")
			.evaluate((element) => getComputedStyle(element).paddingTop),
	).toBe("24px");
	await expect(dialog.locator(".modal-box")).toContainText(`Remove guard ${gate}?`);
	await picture(page, testInfo, "confirm-dialog");
	await dialog.getByRole("button", { name: "Cancel" }).click();
	await expect(dialog).toHaveCount(0);

	// (The chat's pop-out, on an orchestrator page: the chat is drawn in the plugin's shadow root.)
	await call(page, "host_health", {});
	const started = (await call(page, "chat_start", {
		runner: "scripted",
		host: "local",
		directory: "/tmp",
	})) as { id?: string };
	if (started.id !== undefined) {
		chatsMade.set(page, started.id);
	}
	await gotoWorkspace(page, "/ui/");
	await page.getByRole("button", { name: "Chat" }).click();
	const panel = page.locator('[data-panel="orch/chat"]');
	await expect(panel).toBeVisible();
	const popout = panel.getByLabel("Pop the chat out");
	await expect(popout).toBeVisible({ timeout: 15_000 });
	await settle(popout);
	expect(
		await popout.evaluate((element) => getComputedStyle(element).display),
		"the chat's pop-out button uses the shared button style",
	).toMatch(/^(inline-)?flex$/);
	await picture(page, testInfo, "popout");

	// (A placeholder, on a shell page: a plugin with no such page.)
	await gotoWorkspace(page, "/ui/p/hello/nothing");
	await expect(page.getByRole("heading", { name: "hello 0.1.0" })).toBeVisible();
	const placeholder = page.locator("section", { hasText: 'This plugin has no page "nothing".' });
	await expect(placeholder).toBeVisible();
	expect(
		await placeholder.evaluate((element) => getComputedStyle(element).marginTop),
	).toBe("24px");
	expect(
		await placeholder
			.locator("h1")
			.evaluate((element) => getComputedStyle(element).fontWeight),
	).toBe("700");
	await picture(page, testInfo, "placeholder");

	// (An error card, on a shell page whose read fails: the dashboard cannot read its sites.)
	await page.route("**/sites", async (route) => {
		await route.fulfill({
			status: 500,
			contentType: "application/json",
			body: JSON.stringify({ message: "Sites could not be read", hint: "Try again later" }),
		});
	});
	await gotoWorkspace(page, "/ui/");
	const errorCard = page.locator('[role="alert"].alert-error');
	await expect(errorCard).toBeVisible();
	await expect(errorCard).toContainText("Sites could not be read");
	await settle(errorCard);
	expect(
		await errorCard.evaluate((element) => getComputedStyle(element).marginTop),
	).toBe("16px");
	expect(
		await errorCard
			.locator(".font-semibold")
			.evaluate((element) => getComputedStyle(element).fontWeight),
	).toBe("600");
	await picture(page, testInfo, "error-card");
});
