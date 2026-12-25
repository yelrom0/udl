/**
 * Where a sign-in goes on: to the `next` address when there is one, else to the person's start
 * page. On a plain `/ui` page the destination moves to the workspace chosen last (or the only
 * one, or the first) before the router goes on; a `next` that names another workspace's address
 * is loaded anew, so its own shell and router are the ones that answer.
 */

import type { useNavigate } from "@tanstack/react-router";
import { navigate as goTo } from "../plugins/navigation";
import { basePath, routeToWorkspace } from "../workspace";
import { landing } from "./landing";
import { usePeople } from "./store";

const PLAIN = "/ui";

/** A `next` path the login page may return to: only inside `/ui/` on this same origin. */
export function safeNext(next: string | undefined): string | null {
	if (next === undefined || next === "") {
		return null;
	}
	try {
		const base = window.location.origin;
		const url = new URL(next, base);
		if (url.origin !== base) {
			return null;
		}
		if (url.pathname !== PLAIN && !url.pathname.startsWith(`${PLAIN}/`)) {
			return null;
		}
		return `${url.pathname}${url.search}`;
	} catch {
		return null;
	}
}

/** The page base of an address: `/ui` or `/ui/w/<name>` (the whole workspace part). */
export function baseOfAddress(pathname: string): string {
	const match = /^\/ui\/w\/([^/]+)(?:\/|$)/.exec(pathname);
	return match === null ? PLAIN : `${PLAIN}/w/${match[1]}`;
}

/** The router path a `next` address names (its shell base removed). */
export function nextPath(next: string | undefined): string | null {
	const target = safeNext(next);
	if (target === null) {
		return null;
	}
	const base = basePath();
	const prefix = baseOfAddress(target) === base ? base : PLAIN;
	return target === prefix ? "/" : target.slice(prefix.length);
}

/**
 * Where a signed-in page goes on: the router path, or `null` when the browser is already loading
 * another address (another workspace's `next`, or a plain address moved by `routeToWorkspace`).
 */
export async function goOnDestination(next: string | undefined): Promise<string | null> {
	const target = nextPath(next);
	const raw = safeNext(next);
	await usePeople.getState().identify();
	const destination = await landing(target);
	if (raw !== null) {
		const nextBase = baseOfAddress(new URL(raw, window.location.origin).pathname);
		if (nextBase.startsWith(`${PLAIN}/w/`) && nextBase !== basePath()) {
			window.location.assign(raw);
			return null;
		}
	}
	if (basePath() === PLAIN) {
		const parsed = new URL(destination, window.location.origin);
		const pathname = parsed.pathname === "/" ? `${PLAIN}/` : `${PLAIN}${parsed.pathname}`;
		const moved = await routeToWorkspace({
			location: { pathname, search: parsed.search, hash: parsed.hash },
		});
		if (!moved) {
			return null;
		}
	}
	return destination;
}

/** Go on after a sign-in has made the page signed in. */
export async function goOnAfter(
	navigate: ReturnType<typeof useNavigate>,
	next: string | undefined,
): Promise<void> {
	const destination = await goOnDestination(next);
	if (destination === null) {
		return;
	}
	if (nextPath(next) !== null) {
		goTo(destination);
		return;
	}
	void navigate({ to: destination });
}
