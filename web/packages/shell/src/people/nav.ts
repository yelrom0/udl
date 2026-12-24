import { UDL } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import type { UIPluginInfo } from "../stores/plugins";

/** The account page's own nav entry (32.4): shown to people, never to the hub's API key. */
export const ACCOUNT_PAGE: NavEntry = { plugin: UDL, title: "Account", to: "/account" };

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

/** Where a person goes after signing in (or from /login while already signed in): the dashboard
 * if they may read it, otherwise the first page in their navigation, otherwise Account. */
export function landingPath(
	pages: readonly NavEntry[],
	manifests: readonly UIPluginInfo[],
	reads: readonly string[],
	hubAdmin: boolean,
	isPerson: boolean,
	manages: readonly string[] = [],
): string {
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
	const first = visiblePages(pages, reads, hubAdmin, isPerson, manages)[0];
	return first?.to ?? "/account";
}

/** The rule a page follows: its area and whether it needs that area's read or admin permission. */
export interface PageRule {
	readonly area: string | null | undefined;
	readonly needs: Needs;
}

/** Normalise an address the way the shell's routes see it. */
function cleanPath(path: string): string {
	return path.replace(/^\/ui(?=\/)/, "").replace(/\/+$/, "") || "/";
}

/** Whether `path` is `to` or a page below it. */
function under(path: string, to: string): boolean {
	const base = cleanPath(to);
	return path === base || (base !== "/" && path.startsWith(`${base}/`));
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
		clean === "/device"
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
