import { describe, expect, it } from "vitest";
import type { NavEntry } from "../plugins/registry";
import type { UIPluginInfo } from "../stores/plugins";
import { pageArea } from "./nav";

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

	it("is a plugin's namespace, or the name of a UI-only plugin", () => {
		expect(pageArea("/p/orch/board", PAGES, [manifest("orch", "orch")])).toBe("orch");
		expect(pageArea("/p/templar/", PAGES, [manifest("templar", null)])).toBe("templar");
		expect(pageArea("/p/unknown/page", PAGES, [])).toBe("unknown");
	});

	it("is null for the account and sign-in pages, which every person may read", () => {
		for (const path of ["/account", "/invite", "/login", "/pair"]) {
			expect(pageArea(path, PAGES, [])).toBeNull();
		}
	});

	it("is undefined for a page that is nowhere", () => {
		expect(pageArea("/nowhere", PAGES, [])).toBeUndefined();
	});
});
