/**
 * The workspace this page is showing, from its address (`/ui/w/<name>/...`), and the one
 * `fetch` every request of the shell uses so that udl answers for that workspace.
 */

export const WORKSPACE_HEADER = "X-UDL-Workspace";

let chosen: string | null = null;

/** The workspace named in the page's address, when it has one. */
export function workspaceFromLocation(): string | null {
	const match = /^\/ui\/w\/([^/]+)(?:\/|$)/.exec(window.location.pathname);
	const name = match?.[1];
	return name === undefined ? null : decodeURIComponent(name);
}

/** The address prefix the shell is served under for this page (`/ui` or `/ui/w/<name>`). */
export function basePath(): string {
	const match = /^(\/ui(?:\/w\/[^/]+)?)(?:\/|$)/.exec(window.location.pathname);
	return match?.[1] ?? "/ui";
}

/** The workspace this page is showing. */
export function currentWorkspace(): string {
	return chosen ?? workspaceFromLocation() ?? "default";
}

/** Choose the workspace for requests made without a page reload (tests, the menu). */
export function setCurrentWorkspace(name: string | null): void {
	chosen = name;
}

/** The page's address for `path` in workspace `name`, under `/ui`. */
export function workspacePath(name: string, path = "/"): string {
	const rest = path.startsWith("/") ? path : `/${path}`;
	return `/ui/w/${encodeURIComponent(name)}${rest === "/" ? "/" : rest}`;
}

/** A same-origin URL (relative or absolute), as udl's own server. */
function sameOrigin(input: RequestInfo | URL): boolean {
	try {
		const raw = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
		return new URL(raw, window.location.origin).origin === window.location.origin;
	} catch {
		return false;
	}
}

/** `fetch`, carrying the page's workspace header on udl's own requests. */
export async function workspaceFetch(
	input: RequestInfo | URL,
	init?: RequestInit,
): Promise<Response> {
	if (!sameOrigin(input)) {
		return globalThis.fetch(input, init);
	}
	const name = currentWorkspace();
	if (name === "default") {
		return globalThis.fetch(input, init);
	}
	const headers = new Headers(init?.headers);
	if (!headers.has(WORKSPACE_HEADER)) {
		headers.set(WORKSPACE_HEADER, name);
	}
	return globalThis.fetch(input, { ...init, headers });
}

/** Add the workspace to an `EventSource` address (which cannot carry headers). */
export function withWorkspaceQuery(path: string): string {
	const name = currentWorkspace();
	if (name === "default" || path.includes("workspace=")) {
		return path;
	}
	return `${path}${path.includes("?") ? "&" : "?"}workspace=${encodeURIComponent(name)}`;
}
