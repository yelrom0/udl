/**
 * The shell's own pages, and its own name: what the drawer shows before any plugin's list has
 * been read (and what every list is drawn beside). It is a module of its own so the plugins'
 * store can start with the shell's pages, without importing the registry that fills it.
 */

import type { NavEntry } from "./registry";

/** What the shell itself contributes: its name, as a plugin's is. */
export const UDL = { name: "udl", version: "0.0.0", baseUrl: "/ui/" } as const;

/** The shell's own pages: what `__root`'s drawer used to hold as one list, and the area each
 * one reads (32.7: the permission area whose `<area>.read` lets a person see it). */
export const OWN_NAV: readonly {
	readonly title: string;
	readonly to: string;
	readonly area: string;
	readonly section?: "main" | "settings";
}[] = [
	{ to: "/", title: "Dashboard", area: "downloads" },
	{ to: "/downloads", title: "Downloads", area: "downloads" },
	{ to: "/sites", title: "Sites", area: "downloads" },
	{ to: "/chains", title: "Chains", area: "downloads" },
	{ to: "/events", title: "Events", area: "events" },
	{ to: "/subscriptions", title: "Subscriptions", area: "automations" },
	{ to: "/actions", title: "Actions", area: "automations" },
	{ to: "/runs", title: "Runs", area: "automations" },
	{ to: "/schedules", title: "Schedules", area: "automations" },
	{ to: "/ai", title: "AI", area: "ai" },
	{ to: "/accounts", title: "Accounts", area: "accounts", section: "settings" },
	{ to: "/plugins", title: "Plugins", area: "settings", section: "settings" },
	{ to: "/databases", title: "Databases", area: "settings", section: "settings" },
	{ to: "/settings", title: "Settings", area: "settings", section: "settings" },
];

/** The shell's own pages, as the navigation's entries (what a page has before the list is read). */
export function ownNav(): NavEntry[] {
	return OWN_NAV.map((item) => ({
		plugin: UDL,
		title: item.title,
		to: item.to,
		area: item.area,
		...(item.section === undefined ? {} : { section: item.section }),
	}));
}
