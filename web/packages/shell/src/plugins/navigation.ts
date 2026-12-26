/**
 * Where the page goes when a plugin says `ctx.navigate(to)`: the shell's router, once it is up
 * (a plugin's own path is not one the shell's typed routes know, so it goes by its path).
 */

let go: (to: string) => void = (to) => {
	window.location.assign(to);
};

/** What the page's history is, as the shell uses it (the router's own `history`). */
export interface History {
	push(path: string): void;
}

/**
 * How the page navigates once it has a router: `to` is a path of the page's (`/sites`,
 * `/p/gmail/inbox`), so the basepath is put in front of it and the router's history moves.
 */
export function routerNavigation(history: History, base: string): (to: string) => void {
	return (to) => {
		history.push(`${base}${to.startsWith("/") ? to : `/${to}`}`);
	};
}

/** Say how the page navigates (the root route's own, with its router). */
export function onNavigate(handler: (to: string) => void): void {
	go = handler;
}

/** Go to `to` (a path of the page's, `/p/gmail/inbox`). */
export function navigate(to: string): void {
	go(to);
}

/** The workspace an address under `/ui` names; no `/ui/w/<name>` is the default workspace. */
function workspaceOf(pathname: string): string {
	const match = /^\/ui\/w\/([^/]+)(?:\/|$)/.exec(pathname);
	if (match === null) {
		return "default";
	}
	const name = match[1] ?? "";
	try {
		return decodeURIComponent(name);
	} catch {
		return name;
	}
}

/**
 * Plain links inside a page (a plugin's pages use them) move the shell's router instead of
 * loading the whole page: a click on a same-origin link under the page's base is taken over,
 * also from a plugin's shadow root. A new tab, a download, a modified click, or a link to
 * another workspace than the page's is the browser's.
 */
export function anchorClicks(history: History, base: string): void {
	document.addEventListener("click", (event) => {
		if (
			event.defaultPrevented ||
			event.button !== 0 ||
			event.metaKey ||
			event.ctrlKey ||
			event.shiftKey ||
			event.altKey
		) {
			return;
		}
		const path = typeof event.composedPath === "function" ? event.composedPath() : [];
		const anchor = path.find((one) => one instanceof HTMLAnchorElement);
		if (!(anchor instanceof HTMLAnchorElement)) {
			return;
		}
		if (anchor.target !== "" || anchor.hasAttribute("download")) {
			return;
		}
		const href = anchor.getAttribute("href");
		if (href === null || href === "" || href.startsWith("#")) {
			return;
		}
		const url = new URL(anchor.href, window.location.href);
		if (url.origin !== window.location.origin) {
			return;
		}
		if (workspaceOf(url.pathname) !== workspaceOf(base)) {
			return;
		}
		if (!(url.pathname === base || url.pathname.startsWith(`${base}/`))) {
			return;
		}
		event.preventDefault();
		history.push(`${url.pathname}${url.search}${url.hash}`);
	});
}
