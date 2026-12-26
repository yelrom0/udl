import { mkdirSync } from "node:fs";
import { expect, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN, SIGNED_OUT } from "./helpers";

// 45.25: udl's logo is the site's icon and stands wherever its name is a sign. The light and dark
// projects run each test in both themes.

test.use({ storageState: SIGNED_IN });

async function iconLinksLoad(page: import("@playwright/test").Page): Promise<void> {
	const icons = await page
		.locator('head link[rel~="icon"], head link[rel="apple-touch-icon"]')
		.evaluateAll((links) =>
			links.map((link) => ({
				rel: link.getAttribute("rel") ?? "",
				href: link.getAttribute("href") ?? "",
			})),
		);
	expect(icons.length).toBeGreaterThanOrEqual(3);
	expect(icons.some((icon) => icon.href === "/ui/favicon.svg")).toBe(true);
	expect(icons.some((icon) => icon.href === "/ui/favicon-32.png")).toBe(true);
	expect(icons.some((icon) => icon.rel === "apple-touch-icon")).toBe(true);
	for (const icon of icons) {
		const response = await page.request.get(new URL(icon.href, page.url()).href);
		expect(response.status(), icon.href).toBe(200);
		expect(response.headers()["content-type"] ?? "", icon.href).toMatch(/^image\//);
	}
	await expect(page.locator('head link[rel="manifest"]')).toHaveAttribute(
		"href",
		"/ui/manifest.webmanifest",
	);
	const manifest = await page.request.get(new URL("/ui/manifest.webmanifest", page.url()).href);
	expect(manifest.status()).toBe(200);
	expect(manifest.headers()["content-type"] ?? "").toContain("application/manifest+json");
}

for (const size of [
	{ name: "computer", width: 1280, height: 800 },
	{ name: "phone", width: 360, height: 780 },
] as const) {
	test(`the header's logo is the udl sign, takes the text's colour and the icons load (${size.name})`, async ({
		page,
	}) => {
		await page.setViewportSize({ width: size.width, height: size.height });
		await gotoWorkspace(page, "/ui/");

		const link = page.locator("header.udl-header").getByRole("link", { name: "udl", exact: true });
		await expect(link).toBeVisible();
		const logo = link.locator('svg[role="img"][aria-label="udl"]');
		await expect(logo).toBeVisible();
		await expect(link).not.toContainText("udl");
		const colours = await link.evaluate((element) => {
			const svg = element.querySelector('svg[role="img"][aria-label="udl"]');
			const path = svg?.querySelector("path");
			return {
				text: getComputedStyle(element).color,
				logo: path === undefined || path === null ? null : getComputedStyle(path).fill,
			};
		});
		expect(colours.logo).toBe(colours.text);

		const header = await page.locator("header.udl-header").boundingBox();
		expect(header).not.toBeNull();
		if (header !== null) {
			expect(header.height).toBeLessThanOrEqual(48.5);
		}
		await iconLinksLoad(page);
	});
}

test.describe("signed out", () => {
	test.use({ storageState: SIGNED_OUT });

	test("the login page draws the logo as its udl heading and names the icons", async ({
		page,
	}, testInfo) => {
		await page.goto("/ui/login");

		const heading = page.getByRole("heading", { level: 1, name: "udl", exact: true });
		await expect(heading).toBeVisible();
		await expect(heading.locator('svg[role="img"][aria-label="udl"]')).toBeVisible();
		await expect(heading).not.toContainText("udl");
		await iconLinksLoad(page);
		const shots = process.env.UDL_E2E_SHOTS?.trim();
		if (shots) {
			mkdirSync(shots, { recursive: true });
			const theme =
				(await page.evaluate(() => document.documentElement.getAttribute("data-theme"))) ??
				testInfo.project.name;
			for (const width of [1280, 360]) {
				await page.setViewportSize({ width, height: width === 360 ? 800 : 900 });
				await page.screenshot({
					path: `${shots}/45.17-final-sign-in-${width}-${theme}.png`,
					fullPage: true,
				});
			}
		}
	});
});
