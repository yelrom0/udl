/**
 * The shell's own pages' breadcrumbs (45.14): where a page sits under the menu. A page at the
 * top of the menu has no trail of one crumb; a page under Settings says so. Titles come from
 * `OWN_NAV` (and `ACCOUNT_PAGE`), never written a second time. Every route of the shell's tree
 * has an entry, so a new page cannot be forgotten (a test checks the map against the tree).
 */

import type { Crumb } from "@udl/ui-sdk";
import { ACCOUNT_PAGE } from "../people/nav";
import { OWN_NAV } from "./own";

/** A page's place: its title (for the way back), and its trail above the heading. */
export interface ShellTrail {
	readonly title: string;
	readonly crumbs: readonly Crumb[];
}

const titles = new Map<string, string>([
	...OWN_NAV.map((one) => [one.to, one.title] as const),
	[ACCOUNT_PAGE.to, ACCOUNT_PAGE.title],
]);

function titleOf(path: string): string {
	return titles.get(path) ?? "";
}

function underSettings(path: string): ShellTrail {
	const title = titleOf(path);
	return {
		title,
		crumbs: [{ label: titleOf("/settings"), href: "/settings" }, { label: title }],
	};
}

function top(path: string): ShellTrail {
	return { title: titleOf(path), crumbs: [] };
}

/** Every route of the shell's own tree, with its trail (auth pages and panels have none). */
export const SHELL_TRAILS: Readonly<Record<string, ShellTrail>> = {
	"/": top("/"),
	"/account": underSettings("/account"),
	"/authorize": { title: "", crumbs: [] },
	"/databases": underSettings("/databases"),
	"/device": { title: "", crumbs: [] },
	"/invite": { title: "", crumbs: [] },
	"/login": { title: "", crumbs: [] },
	"/pair": { title: "", crumbs: [] },
	"/plugins": underSettings("/plugins"),
	"/reset": { title: "", crumbs: [] },
	"/settings": top("/settings"),
	"/accounts": underSettings("/accounts"),
	"/actions": top("/actions"),
	"/ai": top("/ai"),
	"/ai/models/$provider/$": { title: "", crumbs: [] },
	"/chains": top("/chains"),
	"/downloads": top("/downloads"),
	"/events": top("/events"),
	"/runs": top("/runs"),
	"/schedules": top("/schedules"),
	"/sites": top("/sites"),
	"/subscriptions": top("/subscriptions"),
	"/p/$plugin/$": { title: "", crumbs: [] },
	"/panel/$plugin/$id": { title: "", crumbs: [] },
};

/** The trail for a shell page at `path`, or null when it is not one of the shell's own. */
export function shellTrail(path: string): ShellTrail | null {
	const found = SHELL_TRAILS[path];
	if (found !== undefined) {
		return found;
	}
	const model = /^\/ai\/models\/[^/]+\/(.+)$/.exec(path);
	if (model !== null) {
		const encoded = model[1] ?? "";
		let name = encoded;
		try {
			name = decodeURIComponent(encoded);
		} catch {
			// (A malformed escape is shown as written.)
		}
		return {
			title: name,
			crumbs: [{ label: titleOf("/ai"), href: "/ai" }, { label: name }],
		};
	}
	return null;
}
