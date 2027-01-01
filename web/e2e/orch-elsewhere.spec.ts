import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

// What waits in a person's other projects (45.41): a page of a project where nothing waits says
// what does elsewhere, and one click opens it in its own workspace and project.
test.use({ storageState: SIGNED_IN });

const SINCE = "2027-01-01T08:30:00Z";

function line(kind: string, key: string, title: string, project: string): Record<string, unknown> {
	return {
		kind,
		key,
		title,
		project,
		blocking: false,
		since: SINCE,
		task: kind === "merge" ? key : null,
	};
}

/** Two workspaces: nothing waits in this one, and much in the other. */
async function waitsInOther(page: Page): Promise<void> {
	await page.route("**/session/workspaces", (route) =>
		route.fulfill({ json: { workspaces: ["default", "other"] } }),
	);
	await page.route("**/plugins/orch/waiting*", async (route) => {
		const isOther = route.request().headers()["x-udl-workspace"] === "other";
		const lines = isOther
			? [
					line("question", "Q-7", `Which colour? ${"x".repeat(140)}`, "platform"),
					...Array.from({ length: 2 }, (_, index) =>
						line("action", `A-${index + 1}`, `Something to do ${index + 1}`, "infrastructure"),
					),
					line("merge", "1.1", `A pull ${"x".repeat(140)}`, "platform"),
					...Array.from({ length: 6 }, (_, index) =>
						line("merge", `2.${index + 1}`, `Ready to merge ${index + 1}`, "infrastructure"),
					),
				]
			: [];
		await route.fulfill({ json: { lines, updated_at: SINCE } });
	});
}

test("a page where nothing waits lists what waits elsewhere, at a computer's and a phone's width", async ({
	page,
}) => {
	await waitsInOther(page);
	for (const width of [1280, 360]) {
		await page.setViewportSize({ width, height: 900 });
		await gotoWorkspace(page, "/ui/p/orch/inbox");
		const card = page.getByRole("region", { name: "In your other projects" });
		await expect(card).toBeVisible();
		await expect(card.getByText("other › platform")).toBeVisible();
		await expect(card.getByRole("link")).toHaveCount(5);
		await expect(card.getByText(/^(Q-7|A-1)$/)).toHaveCount(0);
		const isWider = await page.evaluate(
			() => document.documentElement.scrollWidth > window.innerWidth + 1,
		);
		expect(isWider).toBe(false);
		const shots = process.env.UDL_E2E_SHOTS?.trim();
		if (shots) {
			mkdirSync(shots, { recursive: true });
			const theme = test.info().project.name;
			await page.screenshot({ path: `${shots}/45.41-inbox-${width}-${theme}.png` });
		}
		await card.getByRole("button", { name: "Show 2 more" }).click();
		await expect(card.getByRole("link")).toHaveCount(7);
	}
});

test("each page lists its own kind, and a click opens it in its workspace and project", async ({
	page,
}) => {
	await waitsInOther(page);
	await gotoWorkspace(page, "/ui/p/orch/actions");
	const card = page.getByRole("region", { name: "In your other projects" });
	await expect(card.getByText("Q-7")).toHaveCount(0);
	await expect(card.getByRole("link", { name: "A-1 " })).toBeVisible();

	await gotoWorkspace(page, "/ui/p/orch/questions");
	await expect(card.getByRole("link")).toHaveCount(1);
	await card.getByRole("link", { name: /^Q-7/ }).click();
	await expect(page).toHaveURL(/\/ui\/w\/other\/p\/orch\/questions\/Q-7\?project=platform$/);
	expect(await page.evaluate(() => localStorage.getItem("udl.orch.project:other"))).toBe(
		"platform",
	);
});
