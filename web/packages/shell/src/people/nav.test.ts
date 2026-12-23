import { describe, expect, it } from "vitest";
import { ownNav, UDL } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import { routeTree } from "../routeTree.gen";
import type { UIPluginInfo } from "../stores/plugins";
import {
	ACCOUNT_PAGE,
	landingPath,
	mayReadArea,
	mayReadPlugin,
	pageArea,
	pageRule,
	pluginArea,
	visiblePages,
} from "./nav";

const PAGES: readonly NavEntry[] = [
	{
		plugin: { name: "udl", version: "0.0.0", baseUrl: "/ui/" },
		title: "Downloads",
		to: "/downloads",
		area: "downloads",
	},
	{
		plugin: { name: "udl", version: "0.0.0", baseUrl: "/ui/" },
		title: "Settings",
		to: "/settings",
		area: "settings",
	},
];

function manifest(name: string, plugin: string | null): UIPluginInfo {
	return {
		name,
		version: "0.1.0",
		base_url: `/ui/plugins/${name}/`,
		entry_url: `/ui/plugins/${name}/index.js`,
		styles: [],
		isolation: "shadow",
		contributes: {},
		plugin,
	};
}

describe("the area a page reads", () => {
	it("is the shell's own page's area", () => {
		expect(pageArea("/downloads", PAGES, [])).toBe("downloads");
		expect(pageArea("/ui/settings", PAGES, [])).toBe("settings");
	});

	it("is a plugin's namespace, or null for a UI-only plugin", () => {
		expect(pageArea("/p/orch/board", PAGES, [manifest("orch", "orch")])).toBe("orch");
		expect(pageArea("/p/templar/", PAGES, [manifest("templar", null)])).toBeNull();
		expect(pageArea("/p/unknown/page", PAGES, [])).toBe("unknown");
	});

	it("is null for the account, sign-in, pairing and OAuth pages, which every person may read", () => {
		for (const path of ["/account", "/invite", "/login", "/pair", "/authorize", "/device"]) {
			expect(pageArea(path, PAGES, [])).toBeNull();
		}
	});

	it("opens the OAuth consent and device pages to every signed-in person", () => {
		for (const path of ["/authorize", "/device"]) {
			expect(pageRule(path, PAGES, [])).toEqual({ area: null, needs: "read" });
		}
	});

	it("is the plugin's namespace for a panel window, as for its pages", () => {
		expect(pageArea("/panel/orch/chat", PAGES, [manifest("orch", "orch")])).toBe("orch");
		expect(pageArea("/panel/templar/chat", PAGES, [manifest("templar", null)])).toBeNull();
		expect(pageArea("/panel/unknown/chat", PAGES, [])).toBe("unknown");
	});

	it("is undefined for a page that is nowhere", () => {
		expect(pageArea("/nowhere", PAGES, [])).toBeUndefined();
	});

	it("gives every route the shell has an area (a string or null)", () => {
		interface TreeRoute {
			readonly options?: unknown;
			readonly children?: unknown;
		}
		const childrenOf = (route: TreeRoute): readonly TreeRoute[] =>
			Array.isArray(route.children)
				? route.children.filter(
						(child: unknown): child is TreeRoute => typeof child === "object" && child !== null,
					)
				: [];
		const pathOf = (route: TreeRoute): string | undefined => {
			const options = route.options;
			if (
				typeof options === "object" &&
				options !== null &&
				"path" in options &&
				typeof options.path === "string"
			) {
				return options.path;
			}
			return undefined;
		};
		const paths = (route: TreeRoute): string[] => {
			const path = pathOf(route);
			return [
				...(path === undefined ? [] : [path]),
				...childrenOf(route).flatMap((child) => paths(child)),
			];
		};
		const all = childrenOf(routeTree).flatMap((route) => paths(route));
		expect(all.length).toBeGreaterThan(0);
		for (const path of all) {
			expect(pageArea(path, ownNav(), []), `${path} has no area`).not.toBeUndefined();
		}
	});

	it("gives a plugin's area from its manifest, or its name when it is unknown", () => {
		expect(pluginArea("orch", [manifest("orch", "orch")])).toBe("orch");
		expect(pluginArea("templar", [manifest("templar", null)])).toBeNull();
		expect(pluginArea("unknown", [])).toBe("unknown");
	});

	it("lets the key's owner, a hub admin and an open area through, and checks a person's reads", () => {
		expect(mayReadArea("orch", [], false, false)).toBe(true);
		expect(mayReadArea("orch", [], true, true)).toBe(true);
		expect(mayReadArea(null, [], false, true)).toBe(true);
		expect(mayReadArea(undefined, [], false, true)).toBe(true);
		expect(mayReadArea("orch", ["orch"], false, true)).toBe(true);
		expect(mayReadArea("orch", [], false, true)).toBe(false);
	});

	it("checks a plugin's contribution by the same rule", () => {
		const manifests = [manifest("orch", "orch"), manifest("templar", null)];
		expect(mayReadPlugin("orch", manifests, [], false, true)).toBe(false);
		expect(mayReadPlugin("orch", manifests, ["orch"], false, true)).toBe(true);
		expect(mayReadPlugin("templar", manifests, [], false, true)).toBe(true);
		expect(mayReadPlugin("orch", manifests, [], false, false)).toBe(true);
	});

	it("shows a person only the pages they may read, then Account", () => {
		const pages = [
			...PAGES,
			{
				plugin: UDL,
				title: "Templar",
				to: "/p/templar/",
				area: null,
			},
		];
		expect(visiblePages(pages, [], false, false)).toEqual(pages);
		expect(visiblePages(pages, ["settings"], false, true)).toEqual([
			PAGES[1],
			pages[2],
			ACCOUNT_PAGE,
		]);
		expect(visiblePages(pages, [], true, true)).toEqual([...pages, ACCOUNT_PAGE]);
		expect(visiblePages(pages, [], false, true)).toEqual([pages[2], ACCOUNT_PAGE]);
	});

	it("lands a person on the dashboard, else their first readable page, else Account", () => {
		const pages = [
			{
				plugin: UDL,
				title: "Dashboard",
				to: "/",
				area: "downloads",
			},
			...PAGES,
		];
		expect(landingPath(pages, [], [], false, false)).toBe("/");
		expect(landingPath(pages, [], ["downloads"], false, true)).toBe("/");
		expect(landingPath(pages, [], ["settings"], false, true)).toBe("/settings");
		expect(landingPath(pages, [], [], false, true)).toBe("/account");
	});
});

describe("a page that needs the area's admin permission (32.10)", () => {
	const HUB_PAGES: readonly NavEntry[] = [
		{
			plugin: { name: "hub-members", version: "", baseUrl: "/ui/" },
			title: "Members",
			to: "/p/hub-members/",
			area: "people",
		},
		{
			plugin: { name: "hub-invitations", version: "", baseUrl: "/ui/" },
			title: "Invitations",
			to: "/p/hub-invitations/",
			area: "people",
			needs: "admin",
		},
		{
			plugin: { name: "hub-tokens", version: "", baseUrl: "/ui/" },
			title: "Tokens",
			to: "/p/hub-tokens/",
			area: null,
		},
		{
			plugin: { name: "hub-admin", version: "", baseUrl: "/ui/" },
			title: "Hub",
			to: "/p/hub-admin/",
			area: "hub",
			needs: "admin",
		},
	];

	it("lets a person through on manages, not reads, and lets the key's owner and a hub admin through", () => {
		expect(mayReadArea("people", ["people"], false, true, "admin", [])).toBe(false);
		expect(mayReadArea("people", ["people"], false, true, "admin", ["people"])).toBe(true);
		expect(mayReadArea("people", [], true, true, "admin", [])).toBe(true);
		expect(mayReadArea("people", [], false, false, "admin", [])).toBe(true);
		expect(mayReadArea("people", ["people"], false, true, "read", [])).toBe(true);
		expect(mayReadArea("people", [], false, true, "read", ["people"])).toBe(false);
	});

	it("shows a member the members and tokens pages, an admin also invitations, and a hub admin also the hub's", () => {
		expect(visiblePages(HUB_PAGES, ["people"], false, true, [])).toEqual([
			HUB_PAGES[0],
			HUB_PAGES[2],
			ACCOUNT_PAGE,
		]);
		expect(visiblePages(HUB_PAGES, ["people"], false, true, ["people"])).toEqual([
			HUB_PAGES[0],
			HUB_PAGES[1],
			HUB_PAGES[2],
			ACCOUNT_PAGE,
		]);
		expect(visiblePages(HUB_PAGES, [], true, true, [])).toEqual([...HUB_PAGES, ACCOUNT_PAGE]);
		expect(visiblePages(HUB_PAGES, [], false, false, [])).toEqual(HUB_PAGES);
	});

	it("lands an admin who only manages people on the invitations page", () => {
		expect(landingPath(HUB_PAGES, [], [], false, true, ["people"])).toBe("/p/hub-invitations/");
		expect(landingPath(HUB_PAGES, [], [], false, true, [])).toBe("/p/hub-tokens/");
	});

	it("gives a generated hub page its area and needs from its nav entry", () => {
		expect(pageRule("/p/hub-members/", HUB_PAGES, [])).toEqual({
			area: "people",
			needs: "read",
		});
		expect(pageRule("/p/hub-invitations/invite", HUB_PAGES, [])).toEqual({
			area: "people",
			needs: "admin",
		});
		expect(pageRule("/p/hub-tokens/", HUB_PAGES, [])).toEqual({ area: null, needs: "read" });
		expect(pageRule("/p/hub-admin/", HUB_PAGES, [])).toEqual({ area: "hub", needs: "admin" });
		// (A panel window keeps the plugin's read rule.)
		expect(pageRule("/panel/hub-invitations/x", HUB_PAGES, [])).toEqual({
			area: "hub-invitations",
			needs: "read",
		});
	});
});
