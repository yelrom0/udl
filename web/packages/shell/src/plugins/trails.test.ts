import { describe, expect, it } from "vitest";
import { routeTree } from "../routeTree.gen";
import { SHELL_TRAILS, shellTrail } from "./trails";

interface RouteShape {
	readonly fullPath?: string;
	readonly children?: readonly RouteShape[];
}

function pathsOf(route: RouteShape): string[] {
	const found = route.fullPath === undefined ? [] : [route.fullPath];
	return [...found, ...(route.children ?? []).flatMap((one) => pathsOf(one))];
}

describe("the shell's own trails (45.14)", () => {
	it("has an entry for every route of the shell's tree", () => {
		const tree = routeTree as unknown as RouteShape;
		const paths = pathsOf(tree)
			.map((one) => {
				const clean = one.length > 1 ? one.replace(/\/+$/, "") : one;
				return clean === "" ? "/" : clean;
			})
			.filter((one) => one !== "/__root__");
		for (const path of paths) {
			expect(Object.hasOwn(SHELL_TRAILS, path), `no trail entry for ${path}`).toBe(true);
		}
	});

	it("puts pages under Settings under a Settings link, and top-level pages have no trail", () => {
		expect(shellTrail("/accounts")?.crumbs).toEqual([
			{ label: "Settings", href: "/settings" },
			{ label: "Accounts" },
		]);
		expect(shellTrail("/plugins")?.crumbs).toEqual([
			{ label: "Settings", href: "/settings" },
			{ label: "Plugins" },
		]);
		expect(shellTrail("/settings")?.crumbs).toEqual([]);
		expect(shellTrail("/")?.crumbs).toEqual([]);
		expect(shellTrail("/login")?.crumbs).toEqual([]);
		expect(shellTrail("/p/$plugin/$")?.crumbs).toEqual([]);
		expect(shellTrail("/nowhere")).toBeNull();
	});

	it("takes titles from the menu's own titles", () => {
		expect(shellTrail("/accounts")?.title).toBe("Accounts");
		expect(shellTrail("/")?.title).toBe("Dashboard");
		expect(shellTrail("/account")?.title).toBe("Account");
	});
});
