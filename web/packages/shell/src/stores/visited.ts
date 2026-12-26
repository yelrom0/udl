/**
 * The pages this tab has visited (45.14): at most 30, one per path, newest last, in
 * sessionStorage. Nothing of the signing-in pages, and no address with a `code`, `token` or
 * `state` in its query. The router fills it, plugins' `ctx.navigate` does too, and a plugin may
 * remember the title of the page it is drawing.
 */

import type { VisitedPage } from "@udl/ui-sdk";
import { basePath } from "../workspace";

const KEY = "udl.visited";
const MOST = 30;

/** The pages that never go into the trail. */
const NEVER: readonly string[] = ["/login", "/pair", "/invite", "/reset", "/authorize", "/device"];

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

/** Whether an address has a sign-in value in its query (never kept). */
function hasSignInValue(address: string): boolean {
	try {
		const url = new URL(address, window.location.origin);
		for (const name of url.searchParams.keys()) {
			const lower = name.toLowerCase();
			if (lower === "code" || lower === "token" || lower === "state") {
				return true;
			}
		}
		return false;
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
				found.push({ path: item.path, address: item.address, title: item.title });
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

/** The visited pages, oldest first. */
export function visitedPages(): readonly VisitedPage[] {
	return read();
}

/** Remember a visit: one entry per path, newest last, at most 30. */
export function recordVisit(entry: { path: string; address: string; title?: string }): void {
	const path = normalizePath(entry.path);
	if (neverKept(path) || hasSignInValue(entry.address)) {
		return;
	}
	const entries = read();
	const was = entries.find((one) => one.path === path);
	const title = entry.title !== undefined && entry.title !== "" ? entry.title : (was?.title ?? "");
	const next = entries.filter((one) => one.path !== path);
	next.push({ path, address: entry.address, title });
	write(next);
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

/** The last address this tab had for `path`, or null. */
export function lastAddress(path: string): string | null {
	const wanted = normalizePath(path);
	return read().find((one) => one.path === wanted)?.address ?? null;
}

/** The page before the current one, or null on a first page. */
export function cameFrom(): VisitedPage | null {
	const entries = read();
	if (entries.length === 0) {
		return null;
	}
	const current = normalizePath(window.location.pathname);
	const last = entries[entries.length - 1];
	if (last !== undefined && last.path === current) {
		return entries.length >= 2 ? (entries[entries.length - 2] ?? null) : null;
	}
	return last ?? null;
}

/** Remember the title of the page being drawn (the newest entry for the current path). */
export function rememberTitle(title: string): void {
	const trimmed = title.trim();
	if (trimmed === "") {
		return;
	}
	const current = normalizePath(window.location.pathname);
	const entries = read();
	const at = entries.findIndex((one) => one.path === current);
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

/** Forget every visited page (signing out). */
export function clearVisited(): void {
	try {
		sessionStorage.removeItem(KEY);
	} catch {
		// (Nothing kept to clear.)
	}
}
