import { UDL } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import type { UIPluginInfo } from "../stores/plugins";

/** The account page's own nav entry (32.4): shown to people, never to the hub's API key. */
export const ACCOUNT_PAGE: NavEntry = {
	plugin: UDL,
	title: "Account",
	to: "/account",
	section: "settings",
};

/** Whether a page needs the area's read permission or its admin permission (32.10). */
export type Needs = "read" | "admin";

/** A plugin's area: its namespace when it belongs to a plugin, or `null` for a UI-only plugin
 * (which reads nothing of its own and everybody may open). */
export function pluginArea(name: string, manifests: readonly UIPluginInfo[]): string | null {
	const manifest = manifests.find((info) => info.name === name);
	return manifest === undefined ? name : manifest.plugin;
}

/** The one rule for a page or a contribution: the key's owner and a hub admin see everything;
 * a person sees what their role reads (or, for a page that says `needs: "admin"`, what their
 * role administers); `null` (and an address that is no page at all) is open to everybody. */
export function mayReadArea(
	area: string | null | undefined,
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
	needs: Needs = "read",
	manages: readonly string[] = [],
): boolean {
	if (!isPerson || hubAdmin) {
		return true;
	}
	if (area === null || area === undefined) {
		return true;
	}
	return (needs === "admin" ? manages : reads).includes(area);
}

/** Whether a person may read a plugin's contribution (a header point, a panel). */
export function mayReadPlugin(
	plugin: string,
	manifests: readonly UIPluginInfo[],
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
): boolean {
	return mayReadArea(pluginArea(plugin, manifests), reads, hubAdmin, isPerson);
}

/** The pages a person's navigation shows: those whose area they may read or administer, then
 * Account. */
export function visiblePages(
	pages: readonly NavEntry[],
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
	manages: readonly string[] = [],
): readonly NavEntry[] {
	if (!isPerson) {
		return pages;
	}
	return [
		...pages.filter(
			(page) =>
				page.area !== undefined &&
				mayReadArea(page.area, reads, hubAdmin, isPerson, page.needs ?? "read", manages),
		),
		ACCOUNT_PAGE,
	];
}

/** The saved start page's address, or null when the preference has none (45.9). */
export function startPageOf(value: unknown): string | null {
	if (typeof value !== "object" || value === null || Array.isArray(value)) {
		return null;
	}
	const to = Reflect.get(value, "to");
	return typeof to === "string" && to !== "" ? to : null;
}

/** Where a person goes after signing in (or from /login while already signed in): `next` when
 * asked to go on, then the chosen start page when it is still one of their pages, then the
 * dashboard if they may read it, otherwise the first page in their navigation, otherwise
 * Account. A saved address is only compared with their own entries and never followed as it
 * stands (45.9). */
export function landingPath(
	pages: readonly NavEntry[],
	manifests: readonly UIPluginInfo[],
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
	manages: readonly string[] = [],
	startPage: unknown = null,
	next: string | null = null,
): string {
	if (next !== null && next !== "" && next.startsWith("/") && !next.startsWith("//")) {
		return next;
	}
	const shown = visiblePages(pages, reads, hubAdmin, isPerson, manages);
	const chosen = startPageOf(startPage);
	if (chosen !== null) {
		const clean = cleanPath(chosen);
		const match = shown.find((page) => cleanPath(page.to) === clean);
		if (match !== undefined) {
			return match.to;
		}
	}
	if (!isPerson) {
		return "/";
	}
	const dashboard = pageRule("/", pages, manifests);
	if (
		dashboard.area !== undefined &&
		mayReadArea(dashboard.area, reads, hubAdmin, isPerson, dashboard.needs, manages)
	) {
		return "/";
	}
	const first = shown[0];
	return first?.to ?? "/account";
}

/** The rule a page follows: its area and whether it needs that area's read or admin permission. */
export interface PageRule {
	readonly area: string | null | undefined;
	readonly needs: Needs;
}

/** Normalise an address the way the shell's routes see it. */
export function cleanPath(path: string): string {
	return path.replace(/^\/ui(?=\/)/, "").replace(/\/+$/, "") || "/";
}

/** Whether `path` is `to` or a page below it. */
function under(path: string, to: string): boolean {
	const base = cleanPath(to);
	return path === base || (base !== "/" && path.startsWith(`${base}/`));
}

/** The pages the main menu shows: everything without a section (45.7). */
export function mainPages(pages: readonly NavEntry[]): readonly NavEntry[] {
	return pages.filter((page) => page.section !== "settings");
}

/** The pages the Settings list shows, in the order they are listed (45.7). */
export function settingsPages(pages: readonly NavEntry[]): readonly NavEntry[] {
	return pages.filter((page) => page.section === "settings");
}

/** The first settings page this person may open: where the main menu's Settings goes. */
export function firstSettingsPage(pages: readonly NavEntry[]): NavEntry | undefined {
	return settingsGroups(pages)[0]?.pages[0];
}

/** Whether `path` is one of the settings pages (so the Settings entry is active). */
export function isSettingsPath(path: string, pages: readonly NavEntry[]): boolean {
	const clean = cleanPath(path);
	return settingsPages(pages).some((page) => under(clean, page.to));
}

/** One group of the Settings list: a heading and its pages. */
export interface SettingsGroup {
	readonly title: string;
	readonly pages: readonly NavEntry[];
}

const SETTINGS_GROUPS: readonly { readonly title: string; readonly paths: readonly string[] }[] = [
	{ title: "You", paths: ["/account", "/p/hub-tokens"] },
	{ title: "People", paths: ["/p/hub-members", "/p/hub-invitations"] },
	{ title: "Connections", paths: ["/accounts", "/plugins"] },
	{ title: "udl", paths: ["/databases", "/p/hub-admin", "/settings"] },
];

/** The Settings list's groups, in order, with empty groups left out (45.7). */
export function settingsGroups(pages: readonly NavEntry[]): readonly SettingsGroup[] {
	const shown = settingsPages(pages);
	const used = new Set<string>();
	const groups = SETTINGS_GROUPS.map((group) => {
		const found: NavEntry[] = [];
		for (const path of group.paths) {
			if (used.has(path)) {
				continue;
			}
			const page = shown.find((entry) => cleanPath(entry.to) === path);
			if (page !== undefined) {
				used.add(path);
				found.push(page);
			}
		}
		return { title: group.title, pages: found };
	});
	const rest = shown.filter((page) => !used.has(cleanPath(page.to)));
	if (rest.length > 0) {
		const connections = groups.find((group) => group.title === "Connections");
		if (connections !== undefined) {
			connections.pages = [...connections.pages, ...rest];
		}
	}
	return groups.filter((group) => group.pages.length > 0);
}

/** What the Settings list calls a page: today's Settings page is "General" there (45.7). */
export function settingsTitle(page: NavEntry): string {
	return cleanPath(page.to) === "/settings" ? "General" : page.title;
}

/** What the phone's closed Settings list says where one is: "Settings: Accounts" (45.7). */
export function settingsCurrentTitle(path: string, pages: readonly NavEntry[]): string {
	const clean = cleanPath(path);
	const current = settingsPages(pages).find((page) => under(clean, page.to));
	return current === undefined ? "Settings" : `Settings: ${settingsTitle(current)}`;
}

/** A page in the main menu (45.8): the shell's main pages and one Settings entry, which opens
 * the first settings page this person may use. */
export interface MenuEntry extends NavEntry {
	readonly settingsEntry?: boolean;
}

/** The entries of the main menu, in today's order: the main pages, then Settings. */
export function menuEntries(pages: readonly NavEntry[]): readonly MenuEntry[] {
	const entries: MenuEntry[] = [...mainPages(pages)];
	const first = firstSettingsPage(pages);
	if (first !== undefined) {
		entries.push({ ...first, title: "Settings", settingsEntry: true });
	}
	return entries;
}

/** The hidden addresses a `nav` preference holds, ignoring anything else it may contain. */
export function hiddenOf(value: unknown): readonly string[] {
	if (typeof value !== "object" || value === null || Array.isArray(value)) {
		return [];
	}
	const hidden = Reflect.get(value, "hidden");
	if (!Array.isArray(hidden)) {
		return [];
	}
	return hidden.filter((one): one is string => typeof one === "string");
}

/** The main menu cut by the addresses hidden in the `nav` preference (45.8). An address that is
 * no page any more is ignored here (and kept in the preference). `more` is the hidden entries,
 * `count` adds up their live counts, and `open` is true while the page shown is one of them. */
export interface MenuView {
	readonly shown: readonly NavEntry[];
	readonly more: readonly NavEntry[];
	readonly count: number;
	readonly open: boolean;
}

export function menuOf(
	pages: readonly MenuEntry[],
	hidden: readonly string[],
	path = "",
	settingsActive = false,
): MenuView {
	const hiddenSet = new Set(hidden.map(cleanPath));
	const shown: MenuEntry[] = [];
	const more: MenuEntry[] = [];
	for (const page of pages) {
		const key = page.settingsEntry === true ? "settings" : cleanPath(page.to);
		(hiddenSet.has(key) ? more : shown).push(page);
	}
	const clean = cleanPath(path);
	return {
		shown,
		more,
		count: more.reduce((sum, page) => sum + (page.count ?? 0), 0),
		open: more.some((page) =>
			page.settingsEntry === true ? settingsActive : under(clean, page.to),
		),
	};
}

/** The rule a page follows, from its path: an own page's area from the shell's list, a
 * plugin's page from its generated entry or its namespace (`null` for the account, sign-in and
 * panel-window pages, and for a UI-only plugin's pages, which every person may open;
 * `undefined` when no page is there). */
export function pageRule(
	path: string,
	pages: readonly NavEntry[],
	manifests: readonly UIPluginInfo[],
): PageRule {
	const clean = cleanPath(path);
	if (
		clean === "/account" ||
		clean === "/invite" ||
		clean === "/login" ||
		clean === "/pair" ||
		clean === "/reset" ||
		clean === "/panel" ||
		clean === "/authorize" ||
		clean === "/device" ||
		clean === "/another-device" ||
		clean.startsWith("/security-key/")
	) {
		return { area: null, needs: "read" };
	}
	if (clean.startsWith("/p/") || clean.startsWith("/panel/")) {
		const plugin = clean.split("/")[2] ?? "";
		if (plugin === "") {
			return { area: undefined, needs: "read" };
		}
		if (clean.startsWith("/p/")) {
			const entry = pages.find(
				(page) => page.plugin.name === plugin && page.to === `/p/${plugin}/`,
			);
			if (entry !== undefined && entry.area !== undefined) {
				return { area: entry.area, needs: entry.needs ?? "read" };
			}
		}
		return { area: pluginArea(plugin, manifests), needs: "read" };
	}
	const own = pages.find((page) => page.plugin.name === UDL.name && under(clean, page.to));
	if (own === undefined) {
		return { area: undefined, needs: "read" };
	}
	return { area: own.area, needs: own.needs ?? "read" };
}

/** The area a page reads (see `pageRule`). */
export function pageArea(
	path: string,
	pages: readonly NavEntry[],
	manifests: readonly UIPluginInfo[],
): string | null | undefined {
	return pageRule(path, pages, manifests).area;
}
