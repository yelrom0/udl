import { UDL } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import type { UIPluginInfo } from "../stores/plugins";

/** The account page's own nav entry (32.4): shown to people, never to the hub's API key. */
export const ACCOUNT_PAGE: NavEntry = { plugin: UDL, title: "Account", to: "/account" };

/** A plugin's area: its namespace when it belongs to a plugin, or `null` for a UI-only plugin
 * (which reads nothing of its own and everybody may open). */
export function pluginArea(name: string, manifests: readonly UIPluginInfo[]): string | null {
	const manifest = manifests.find((info) => info.name === name);
	return manifest === undefined ? name : manifest.plugin;
}

/** The one rule for a page or a contribution: the key's owner and a hub admin see everything;
 * a person sees what their role reads; `null` (and an address that is no page at all) is open
 * to everybody. */
export function mayReadArea(
	area: string | null | undefined,
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
): boolean {
	if (!isPerson || hubAdmin) {
		return true;
	}
	if (area === null || area === undefined) {
		return true;
	}
	return reads.includes(area);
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

/** The pages a person's navigation shows: those whose area they may read, then Account. */
export function visiblePages(
	pages: readonly NavEntry[],
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
): readonly NavEntry[] {
	if (!isPerson) {
		return pages;
	}
	return [
		...pages.filter(
			(page) => page.area !== undefined && mayReadArea(page.area, reads, hubAdmin, isPerson),
		),
		ACCOUNT_PAGE,
	];
}

/** Where a person goes after signing in (or from /login while already signed in): the dashboard
 * if they may read it, otherwise the first page in their navigation, otherwise Account. */
export function landingPath(
	pages: readonly NavEntry[],
	manifests: readonly UIPluginInfo[],
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
): string {
	if (!isPerson) {
		return "/";
	}
	const dashboard = pageArea("/", pages, manifests);
	if (dashboard !== undefined && mayReadArea(dashboard, reads, hubAdmin, isPerson)) {
		return "/";
	}
	const first = visiblePages(pages, reads, hubAdmin, isPerson)[0];
	return first?.to ?? "/account";
}

/** The area a page reads, from its path: an own page's area from the shell's list, a plugin's
 * page from its namespace (`null` for the account, sign-in and panel-window pages, and for a
 * UI-only plugin's pages, which every person may read; `undefined` when no page is there). */
export function pageArea(
	path: string,
	pages: readonly NavEntry[],
	manifests: readonly UIPluginInfo[],
): string | null | undefined {
	const clean = path.replace(/^\/ui(?=\/)/, "").replace(/\/+$/, "") || "/";
	if (
		clean === "/account" ||
		clean === "/invite" ||
		clean === "/login" ||
		clean === "/pair" ||
		clean === "/panel" ||
		clean === "/authorize" ||
		clean === "/device"
	) {
		return null;
	}
	if (clean.startsWith("/p/") || clean.startsWith("/panel/")) {
		const plugin = clean.split("/")[2] ?? "";
		if (plugin === "") {
			return undefined;
		}
		return pluginArea(plugin, manifests);
	}
	const own = pages.find(
		(page) =>
			page.plugin.name === UDL.name &&
			(page.to === clean || (page.to !== "/" && clean.startsWith(`${page.to}/`))),
	);
	return own?.area;
}
