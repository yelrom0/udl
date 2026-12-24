import { expect, test } from "@playwright/test";

const REDOC_LOGO = "https://cdn.redoc.ly/redoc/logo-mini.svg";

for (const { path, marker } of [
	{ path: "/docs", marker: ".opblock" },
	{ path: "/redoc", marker: "text=/sites" },
]) {
	test(`the API docs at ${path} stay on udl's origin`, async ({ page, baseURL }) => {
		const origin = new URL(baseURL ?? "http://127.0.0.1").origin;
		const external: string[] = [];
		const errors: string[] = [];
		page.on("console", (message) => {
			if (message.type() === "error") errors.push(message.text());
		});
		page.on("pageerror", (error) => errors.push(error.message));
		await page.route("**/*", (route) => {
			const address = new URL(route.request().url());
			if (address.origin === origin) return route.continue();
			external.push(address.href);
			return route.abort();
		});

		await page.goto(path);
		await expect(page.locator(marker).first()).toBeVisible();
		expect(external.filter((address) => address !== REDOC_LOGO)).toEqual([]);
		expect(errors.filter((error) => !error.includes("cdn.redoc.ly"))).toEqual([]);
	});
}
