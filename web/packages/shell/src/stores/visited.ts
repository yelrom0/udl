/**
 * The pages this tab has visited (45.14): at most 30, one per workspace and path, newest last,
 * in sessionStorage. Nothing of the signing-in pages, and no address with a `code`, `token`,
 * `access_token`, `id_token`, or `state` together with `code`/`error`, in its query or hash.
 * The router fills it, plugins' `ctx.navigate` does too, and a plugin may remember the title of
 * the page it is drawing (even before the visit is recorded).
 */

import type { Crumb, VisitedPage } from "@udl/ui-sdk";
import { basePath, workspaceFromLocation } from "../workspace";
import { person } from "./person";

const KEY = "udl.visited";
const PERSON_KEY = "udl.visited.person";
const MOST = 30;

/** The pages that never go into the trail. */
const NEVER: readonly string[] = [
	"/login",
	"/pair",
	"/invite",
	"/reset",
	"/authorize",
	"/device",
	"/another-device",
];

/** The workspace the open page is showing (a workspace-free page is the default one). */
function currentWorkspaceOfPage(): string {
	return workspaceFromLocation() ?? "default";
}

/** The workspace an address names; one without `/ui/w/<name>` belongs to the open workspace. */
export function workspaceOfAddress(address: string): string {
	try {
		const pathname = new URL(address, window.location.origin).pathname;
		const match = /^\/ui\/w\/([^/]+)(?:\/|$)/.exec(pathname);
		if (match !== null) {
			const name = match[1] ?? "";
			try {
				return decodeURIComponent(name);
			} catch {
				return name;
			}
		}
	} catch {
		// (An address that cannot be parsed belongs to the open workspace.)
	}
	return currentWorkspaceOfPage();
}

/** The path under `/ui` (and any workspace), without a query or a trailing slash. */
export function normalizePath(input: string): string {
	let pathname = input;
	try {
		if (/^[a-z][a-z0-9+.-]*:/i.test(input) || input.startsWith("/")) {
			pathname = new URL(input, window.location.origin).pathname;
		}
	} catch {
		pathname = input.split(/[?#]/)[0] ?? input;
	}
	pathname = pathname.split(/[?#]/)[0] ?? pathname;
	pathname = pathname
		.replace(/^\/ui\/w\/[^/]+(?=\/|$)/, "")
		.replace(/^\/ui(?=\/|$)/, "")
		.replace(/^\/w\/[^/]+(?=\/|$)/, "");
	if (pathname === "") {
		return "/";
	}
	if (!pathname.startsWith("/")) {
		pathname = `/${pathname}`;
	}
	return pathname.length > 1 ? pathname.replace(/\/+$/, "") : pathname;
}

/** Whether an address has a sign-in value in its query or hash (never kept). */
function hasSignInValue(address: string): boolean {
	try {
		const url = new URL(address, window.location.origin);
		const hash = url.hash.startsWith("#") ? url.hash.slice(1) : url.hash;
		const names = [...url.searchParams.keys(), ...new URLSearchParams(hash).keys()].map((name) =>
			name.toLowerCase(),
		);
		if (names.some((name) => ["code", "token", "access_token", "id_token"].includes(name))) {
			return true;
		}
		return names.includes("state") && (names.includes("code") || names.includes("error"));
	} catch {
		return true;
	}
}

/** Whether `path` is a page the trail never keeps. */
export function neverKept(path: string): boolean {
	const normalized = normalizePath(path);
	return NEVER.some((one) => normalized === one || normalized.startsWith(`${one}/`));
}

function read(): VisitedPage[] {
	try {
		const raw = sessionStorage.getItem(KEY);
		if (raw === null) {
			return [];
		}
		const parsed: unknown = JSON.parse(raw);
		if (!Array.isArray(parsed)) {
			return [];
		}
		const found: VisitedPage[] = [];
		for (const item of parsed) {
			if (
				typeof item === "object" &&
				item !== null &&
				"path" in item &&
				"address" in item &&
				"title" in item &&
				typeof item.path === "string" &&
				typeof item.address === "string" &&
				typeof item.title === "string"
			) {
				const workspace =
					"workspace" in item && typeof item.workspace === "string"
						? item.workspace
						: workspaceOfAddress(item.address);
				found.push({ path: item.path, address: item.address, title: item.title, workspace });
			}
		}
		return found.slice(-MOST);
	} catch {
		return [];
	}
}

function write(entries: readonly VisitedPage[]): void {
	try {
		sessionStorage.setItem(KEY, JSON.stringify(entries.slice(-MOST)));
	} catch {
		// (A store that refuses still lets the pages of this tab work; nothing is kept.)
	}
}

/** Titles remembered before their visit was recorded, by workspace and path. */
const pendingTitles = new Map<string, string>();

function titleKey(workspace: string, path: string): string {
	return `${workspace}\u0000${path}`;
}

/** The visited pages, oldest first. */
export function visitedPages(): readonly VisitedPage[] {
	return read();
}

/** Remember a visit: one entry per workspace and path, newest last, at most 30. */
export function recordVisit(entry: {
	path: string;
	address: string;
	title?: string;
	workspace?: string;
}): void {
	const path = normalizePath(entry.path);
	const workspace = entry.workspace ?? workspaceOfAddress(entry.address);
	if (neverKept(path) || hasSignInValue(entry.address)) {
		return;
	}
	const entries = read();
	const was = entries.find((one) => one.workspace === workspace && one.path === path);
	const pending = pendingTitles.get(titleKey(workspace, path));
	const title =
		entry.title !== undefined && entry.title !== "" ? entry.title : (pending ?? was?.title ?? "");
	const next = entries.filter((one) => !(one.workspace === workspace && one.path === path));
	next.push({ path, address: entry.address, title, workspace });
	write(next);
	const owner = person.getState().id;
	if (owner !== null) {
		try {
			sessionStorage.setItem(PERSON_KEY, owner);
		} catch {
			// (Nothing can be kept in this tab.)
		}
	}
}

/** Record where `ctx.navigate` is going, before the router draws it. */
export function recordNavigation(to: string): void {
	const path = normalizePath(to);
	if (neverKept(path)) {
		return;
	}
	const address = to.startsWith("/ui") ? to : `${basePath()}${to.startsWith("/") ? to : `/${to}`}`;
	recordVisit({ path, address });
}

/** The last address this tab had for `path` in the open workspace, or null. */
export function lastAddress(path: string): string | null {
	const wanted = normalizePath(path);
	const workspace = currentWorkspaceOfPage();
	return read().find((one) => one.workspace === workspace && one.path === wanted)?.address ?? null;
}

/** A crumb's address: the last one this tab had for its path, else the crumb's own. */
export function crumbHref(href: string): string {
	return lastAddress(normalizePath(href)) ?? href;
}

/** The page before the current one, or null on a first page. */
export function cameFrom(): VisitedPage | null {
	const entries = read();
	if (entries.length === 0) {
		return null;
	}
	const workspace = currentWorkspaceOfPage();
	const current = normalizePath(window.location.pathname);
	const last = entries[entries.length - 1];
	if (last !== undefined && last.workspace === workspace && last.path === current) {
		return entries.length >= 2 ? (entries[entries.length - 2] ?? null) : null;
	}
	return last ?? null;
}

/**
 * The arrow back to the page before, or undefined when the page before is on the trail or there
 * is none. Another workspace's page is named with its workspace (`Board (a)`); a page with no
 * title says "Back", never an address.
 */
export function wayBack(
	trail: readonly Crumb[] | null | undefined,
): { readonly label: string; readonly href: string } | undefined {
	const previous = cameFrom();
	if (previous === null) {
		return undefined;
	}
	const workspace = currentWorkspaceOfPage();
	const here = normalizePath(window.location.pathname);
	const onTrail =
		previous.workspace === workspace &&
		(previous.path === here ||
			(trail ?? []).some(
				(crumb) => crumb.href !== undefined && normalizePath(crumb.href) === previous.path,
			));
	if (onTrail) {
		return undefined;
	}
	const otherWorkspace = previous.workspace !== workspace;
	const label =
		previous.title === ""
			? "Back"
			: otherWorkspace
				? `${previous.title} (${previous.workspace})`
				: previous.title;
	const href =
		previous.workspace === workspace
			? (lastAddress(previous.path) ?? previous.address)
			: previous.address;
	return { label, href };
}

/** Remember the title of the page being drawn, also when its visit is not recorded yet. */
export function rememberTitle(title: string): void {
	const trimmed = title.trim();
	if (trimmed === "") {
		return;
	}
	const workspace = currentWorkspaceOfPage();
	const current = normalizePath(window.location.pathname);
	pendingTitles.set(titleKey(workspace, current), trimmed);
	const entries = read();
	const at = entries.findIndex((one) => one.workspace === workspace && one.path === current);
	if (at < 0) {
		return;
	}
	const found = entries[at];
	if (found === undefined || found.title === trimmed) {
		return;
	}
	entries[at] = { ...found, title: trimmed };
	write(entries);
}

/** Forget every visited page (signing out, or another person in this tab). */
export function clearVisited(): void {
	pendingTitles.clear();
	try {
		sessionStorage.removeItem(KEY);
		sessionStorage.removeItem(PERSON_KEY);
	} catch {
		// (Nothing kept to clear.)
	}
}

/** The person the kept pages belong to, remembered across a reload of this tab. */
function storedPerson(): string | null {
	try {
		return sessionStorage.getItem(PERSON_KEY);
	} catch {
		return null;
	}
}

let lastPerson = person.getState().id;
person.subscribe((state) => {
	if (state.id === lastPerson) {
		return;
	}
	lastPerson = state.id;
	if (state.id === null) {
		clearVisited();
		return;
	}
	const before = storedPerson();
	if (before !== null && before !== state.id) {
		clearVisited();
	}
});
