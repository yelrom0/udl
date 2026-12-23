import { UDL } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import type { UIPluginInfo } from "../stores/plugins";

/** The account page's own nav entry (32.4): shown to people, never to the hub's API key. */
export const ACCOUNT_PAGE: NavEntry = { plugin: UDL, title: "Account", to: "/account" };

/** The area a page reads, from its path: an own page's area from the shell's list, a plugin's
 * page from its namespace (`null` for the account and sign-in pages, which every person may
 * read; `undefined` when no page is there). */
export function pageArea(
	path: string,
	pages: readonly NavEntry[],
	manifests: readonly UIPluginInfo[],
): string | null | undefined {
	const clean = path.replace(/^\/ui(?=\/)/, "").replace(/\/+$/, "") || "/";
	if (clean === "/account" || clean === "/invite" || clean === "/login" || clean === "/pair") {
		return null;
	}
	if (clean.startsWith("/p/")) {
		const plugin = clean.split("/")[2] ?? "";
		if (plugin === "") {
			return undefined;
		}
		const manifest = manifests.find((info) => info.name === plugin);
		return manifest?.plugin ?? plugin;
	}
	const own = pages.find(
		(page) =>
			page.plugin.name === UDL.name &&
			(page.to === clean || (page.to !== "/" && clean.startsWith(`${page.to}/`))),
	);
	return own?.area;
}
