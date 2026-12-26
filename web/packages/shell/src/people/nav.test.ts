import { describe, expect, it } from "vitest";
import { ownNav, UDL } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import { routeTree } from "../routeTree.gen";
import type { UIPluginInfo } from "../stores/plugins";
import {
	ACCOUNT_PAGE,
	firstSettingsPage,
	hiddenOf,
	isSettingsPath,
	landingPath,
	type MenuEntry,
	mainPages,
	mayReadArea,
	mayReadPlugin,
	menuEntries,
	menuOf,
	pageArea,
	pageRule,
	pluginArea,
	settingsCurrentTitle,
	settingsGroups,
	settingsPages,
	settingsTitle,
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
		for (const path of [
			"/account",
			"/invite",
			"/login",
			"/pair",
			"/authorize",
			"/device",
			"/another-device",
			"/security-key/bob",
		]) {
			expect(pageArea(path, PAGES, [])).toBeNull();
		}
	});

	it("opens the OAuth consent and device pages to every signed-in person", () => {
		for (const path of ["/authorize", "/device", "/another-device"]) {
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

describe("the menu and its hidden entries (45.8)", () => {
	const MENU: readonly MenuEntry[] = [
		{ plugin: UDL, title: "Dashboard", to: "/", area: "downloads" },
		{ plugin: UDL, title: "Chains", to: "/chains", area: "downloads", count: 2 },
		{ plugin: UDL, title: "Events", to: "/events", area: "events", count: 3 },
		{ plugin: UDL, title: "Settings", to: "/accounts", area: "settings", settingsEntry: true },
	];

	it("shows today's entries in order when nothing is hidden", () => {
		const view = menuOf(MENU, []);
		expect(view.shown).toEqual(MENU);
		expect(view.more).toEqual([]);
		expect(view.count).toBe(0);
		expect(view.open).toBe(false);
	});

	it("puts some hidden entries under More, in today's order, and adds up their counts", () => {
		const view = menuOf(MENU, ["/chains", "/events"], "/downloads");
		expect(view.shown.map((page) => page.title)).toEqual(["Dashboard", "Settings"]);
		expect(view.more.map((page) => page.title)).toEqual(["Chains", "Events"]);
		expect(view.count).toBe(5);
		expect(view.open).toBe(false);
	});

	it("can hide every entry and opens More while the page is one of them", () => {
		const all = MENU.map((page) => (page.settingsEntry === true ? "settings" : page.to));
		const view = menuOf(MENU, all, "/chains");
		expect(view.shown).toEqual([]);
		expect(view.more).toEqual(MENU);
		expect(view.open).toBe(true);
		expect(menuOf(MENU, all, "/chains/one").open).toBe(true);
		expect(menuOf(MENU, all, "/nowhere").open).toBe(false);
	});

	it("keeps a hidden Settings entry by its own name, wherever the first settings page is, and opens More on any settings page", () => {
		const hidden = ["settings"];
		const view = menuOf(MENU, hidden, "/downloads", false);
		expect(view.shown.map((page) => page.title)).toEqual(["Dashboard", "Chains", "Events"]);
		expect(view.more.map((page) => page.title)).toEqual(["Settings"]);
		expect(view.open).toBe(false);
		const onSettings = menuOf(MENU, hidden, "/plugins", true);
		expect(onSettings.more.map((page) => page.title)).toEqual(["Settings"]);
		expect(onSettings.open).toBe(true);
		const moved = MENU.map((page) =>
			page.settingsEntry === true ? { ...page, to: "/plugins" } : page,
		);
		const changed = menuOf(moved, hidden, "/plugins", true);
		expect(changed.more.map((page) => page.title)).toEqual(["Settings"]);
		expect(changed.open).toBe(true);
	});

	it("ignores an unknown hidden address and shows a new page", () => {
		const view = menuOf(MENU, ["/gone", "/chains"], "/");
		expect(view.shown.map((page) => page.title)).toEqual(["Dashboard", "Events", "Settings"]);
		expect(view.more.map((page) => page.title)).toEqual(["Chains"]);
		const added = [...MENU, { plugin: UDL, title: "New", to: "/new", area: null }];
		expect(menuOf(added, ["/chains"], "/").shown.map((page) => page.title)).toContain("New");
	});

	it("adds a Settings entry at the end of the menu and reads only string hidden addresses", () => {
		const pages = visiblePages([...ownNav()], [], false, false);
		const entries = menuEntries(pages);
		expect(entries.map((page) => page.title).slice(-2)).toEqual(["AI", "Settings"]);
		expect(entries.at(-1)?.settingsEntry).toBe(true);
		expect(hiddenOf({ hidden: ["/chains", 3, null] })).toEqual(["/chains"]);
		expect(hiddenOf({})).toEqual([]);
		expect(hiddenOf(null)).toEqual([]);
	});
});

describe("the page you start on (45.9)", () => {
	const START_PAGES: readonly NavEntry[] = [
		{ plugin: UDL, title: "Dashboard", to: "/", area: "downloads" },
		{ plugin: UDL, title: "Downloads", to: "/downloads", area: "downloads" },
		{ plugin: UDL, title: "Chains", to: "/chains", area: "downloads" },
		{ plugin: UDL, title: "Events", to: "/events", area: "events" },
		{ plugin: UDL, title: "Settings", to: "/settings", area: "settings", section: "settings" },
	];

	it("lands on a chosen page the person may open, including a settings page or Account", () => {
		expect(landingPath(START_PAGES, [], ["downloads"], false, true, [], { to: "/chains" })).toBe(
			"/chains",
		);
		expect(
			landingPath(START_PAGES, [], ["downloads", "settings"], false, true, [], { to: "/settings" }),
		).toBe("/settings");
		expect(landingPath(START_PAGES, [], ["downloads"], false, true, [], { to: "/account" })).toBe(
			"/account",
		);
	});

	it("falls back to today's rule when the chosen page is no longer allowed, gone, or another site", () => {
		expect(landingPath(START_PAGES, [], ["events"], false, true, [], { to: "/chains" })).toBe(
			"/events",
		);
		expect(landingPath(START_PAGES, [], ["downloads"], false, true, [], { to: "/gone" })).toBe("/");
		expect(
			landingPath(START_PAGES, [], ["downloads"], false, true, [], {
				to: "https://evil.example/ui/x",
			}),
		).toBe("/");
		expect(
			landingPath(START_PAGES, [], ["downloads"], false, true, [], { to: "//evil.example/x" }),
		).toBe("/");
		expect(landingPath(START_PAGES, [], ["downloads"], false, true, [], { to: 3 })).toBe("/");
	});

	it("treats Automatic as today's rule", () => {
		expect(landingPath(START_PAGES, [], ["downloads"], false, true, [], null)).toBe("/");
		expect(landingPath(START_PAGES, [], ["events"], false, true, [], null)).toBe("/events");
	});

	it("lets next beat the chosen page", () => {
		expect(
			landingPath(START_PAGES, [], ["downloads"], false, true, [], { to: "/chains" }, "/authorize"),
		).toBe("/authorize");
	});

	it("gives the owner a chosen page, else the dashboard", () => {
		expect(landingPath(START_PAGES, [], [], false, false, [], { to: "/chains" })).toBe("/chains");
		expect(landingPath(START_PAGES, [], [], false, false, [], null)).toBe("/");
		expect(landingPath(START_PAGES, [], [], false, false, [], { to: "https://evil.example" })).toBe(
			"/",
		);
	});
});

describe("the Settings list (45.7)", () => {
	const HUB_SETTINGS: readonly NavEntry[] = [
		{
			plugin: { name: "hub-members", version: "", baseUrl: "/ui/" },
			title: "Members",
			to: "/p/hub-members/",
			area: "people",
			section: "settings",
		},
		{
			plugin: { name: "hub-invitations", version: "", baseUrl: "/ui/" },
			title: "Invitations",
			to: "/p/hub-invitations/",
			area: "people",
			needs: "admin",
			section: "settings",
		},
		{
			plugin: { name: "hub-tokens", version: "", baseUrl: "/ui/" },
			title: "Tokens",
			to: "/p/hub-tokens/",
			area: null,
			section: "settings",
		},
		{
			plugin: { name: "hub-admin", version: "", baseUrl: "/ui/" },
			title: "Hub",
			to: "/p/hub-admin/",
			area: "hub",
			needs: "admin",
			section: "settings",
		},
	];
	const PAGES = [...ownNav(), ...HUB_SETTINGS];

	const ALL_READS = [
		"downloads",
		"events",
		"automations",
		"ai",
		"accounts",
		"plugins",
		"databases",
		"settings",
		"people",
	];
	const roles = {
		guest: { reads: [], hubAdmin: false, person: true, manages: [] },
		member: { reads: ALL_READS, hubAdmin: false, person: true, manages: [] },
		admin: { reads: ALL_READS, hubAdmin: false, person: true, manages: ["people"] },
		"hub admin": { reads: [], hubAdmin: true, person: true, manages: [] },
		owner: { reads: [], hubAdmin: false, person: false, manages: [] },
	} as const;

	function shown(role: (typeof roles)[keyof typeof roles]): readonly NavEntry[] {
		return visiblePages(PAGES, role.reads, role.hubAdmin, role.person, role.manages);
	}

	it("puts the four own settings pages and the four hub pages under Settings, and nothing else", () => {
		const all = visiblePages(PAGES, [], true, true, []);
		expect(settingsPages(all).map((page) => page.to)).toEqual([
			"/accounts",
			"/plugins",
			"/databases",
			"/settings",
			"/p/hub-members/",
			"/p/hub-invitations/",
			"/p/hub-tokens/",
			"/p/hub-admin/",
			"/account",
		]);
		expect(mainPages(all).map((page) => page.title)).toEqual([
			"Dashboard",
			"Downloads",
			"Sites",
			"Chains",
			"Events",
			"Subscriptions",
			"Actions",
			"Runs",
			"Schedules",
			"AI",
		]);
	});

	it("groups the pages, leaves empty groups out, and calls the old Settings page General", () => {
		const all = shown(roles.admin);
		const groups = settingsGroups(all);
		expect(groups.map((group) => group.title)).toEqual(["You", "People", "Connections", "udl"]);
		expect(groups.map((group) => group.pages.map(settingsTitle))).toEqual([
			["Account", "Tokens"],
			["Members", "Invitations"],
			["Accounts", "Plugins"],
			["Databases", "General"],
		]);
		expect(settingsGroups(shown(roles.guest)).map((group) => group.title)).toEqual(["You"]);
	});

	it("shows each role only its allowed settings pages, and reaches every one from Settings", () => {
		const ownSettings = ["/accounts", "/plugins", "/databases", "/settings"];
		const expected: Record<keyof typeof roles, string[]> = {
			guest: ["/account", "/p/hub-tokens/"],
			member: ["/account", "/p/hub-tokens/", "/p/hub-members/", ...ownSettings],
			admin: [
				"/account",
				"/p/hub-tokens/",
				"/p/hub-members/",
				"/p/hub-invitations/",
				...ownSettings,
			],
			"hub admin": [
				"/account",
				"/p/hub-tokens/",
				"/p/hub-members/",
				"/p/hub-invitations/",
				...ownSettings,
				"/p/hub-admin/",
			],
			owner: [
				"/p/hub-tokens/",
				"/p/hub-members/",
				"/p/hub-invitations/",
				...ownSettings,
				"/p/hub-admin/",
			],
		};
		for (const [name, role] of Object.entries(roles)) {
			const pages = shown(role);
			const inSettings = settingsGroups(pages).flatMap((group) =>
				group.pages.map((page) => page.to),
			);
			expect(new Set(inSettings), name).toEqual(new Set(expected[name as keyof typeof roles]));
			expect(inSettings.length, name).toBe(expected[name as keyof typeof roles].length);
			const first = firstSettingsPage(pages);
			expect(first, name).toBeDefined();
			expect(inSettings, name).toContain(first?.to);
			expect(inSettings[0], name).toBe(first?.to);
		}
	});

	it("is active on every settings page and on none of the main pages", () => {
		const pages = shown(roles.admin);
		for (const page of settingsPages(pages)) {
			expect(isSettingsPath(page.to, pages), page.to).toBe(true);
		}
		for (const page of mainPages(pages)) {
			expect(isSettingsPath(page.to, pages), page.to).toBe(false);
		}
		expect(isSettingsPath("/p/hub-members/invite", pages)).toBe(true);
		expect(isSettingsPath("/nowhere", pages)).toBe(false);
	});

	it("says where one is on a phone, and calls the old Settings page General", () => {
		const pages = shown(roles.admin);
		expect(settingsCurrentTitle("/p/hub-members/", pages)).toBe("Settings: Members");
		expect(settingsCurrentTitle("/p/hub-members/invite", pages)).toBe("Settings: Members");
		expect(settingsCurrentTitle("/settings", pages)).toBe("Settings: General");
		expect(settingsCurrentTitle("/nowhere", pages)).toBe("Settings");
	});
});
