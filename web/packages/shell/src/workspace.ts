/**
 * The workspace this page is showing, from its address (`/ui/w/<name>/...`), and the one
 * `fetch` every request of the shell uses so that udl answers for that workspace.
 */

export const WORKSPACE_HEADER = "X-UDL-Workspace";

/** The addresses that have no workspace in them, as before: sign-in, invitation, reset, pairing,
 *  authorize and device. */
export const WORKSPACE_FREE_PATHS: readonly string[] = [
	"/login",
	"/invite",
	"/reset",
	"/pair",
	"/authorize",
	"/device",
];

/** Whether `pathname` is one of the workspace-free addresses under `/ui`. */
export function workspaceFreePath(pathname: string): boolean {
	const rest = pathname.startsWith("/ui") ? pathname.slice("/ui".length) || "/" : pathname;
	return WORKSPACE_FREE_PATHS.some((one) => rest === one || rest.startsWith(`${one}/`));
}

let chosen: string | null = null;

/** The workspace named in the page's address, when it has one. */
export function workspaceFromLocation(): string | null {
	const match = /^\/ui\/w\/([^/]+)(?:\/|$)/.exec(window.location.pathname);
	const name = match?.[1];
	if (name === undefined) {
		return null;
	}
	try {
		return decodeURIComponent(name);
	} catch {
		// (A malformed escape names a workspace that isn't available, not a blank page.)
		return name;
	}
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
	if (name === "default") {
		return path;
	}
	const hashAt = path.indexOf("#");
	const beforeHash = hashAt >= 0 ? path.slice(0, hashAt) : path;
	const hash = hashAt >= 0 ? path.slice(hashAt) : "";
	const question = beforeHash.indexOf("?");
	const query = new URLSearchParams(question >= 0 ? beforeHash.slice(question + 1) : "");
	if (query.has("workspace")) {
		return path;
	}
	return `${beforeHash}${question >= 0 ? "&" : "?"}workspace=${encodeURIComponent(name)}${hash}`;
}

/** The key for what this browser keeps, scoped by workspace (`default` keeps the plain key). */
export function scopedKey(base: string): string {
	const workspace = workspaceFromLocation();
	return workspace === null || workspace === "default" ? base : `${base}:${workspace}`;
}

/** The workspaces this person may open, or `null` when the list cannot be read. */
export async function readWorkspaces(): Promise<string[] | null> {
	try {
		const answer = await globalThis.fetch("/session/workspaces", {
			credentials: "same-origin",
		});
		if (!answer.ok) {
			return null;
		}
		const body: unknown = await answer.json();
		if (
			typeof body === "object" &&
			body !== null &&
			"workspaces" in body &&
			Array.isArray(body.workspaces)
		) {
			return body.workspaces.filter((one): one is string => typeof one === "string");
		}
		return null;
	} catch {
		return null;
	}
}

async function readLastWorkspace(): Promise<string | null> {
	try {
		const saved = await globalThis.fetch("/session/preferences", {
			credentials: "same-origin",
		});
		if (!saved.ok) {
			return null;
		}
		const values: unknown = await saved.json();
		if (typeof values === "object" && values !== null && "workspace" in values) {
			const value = values.workspace;
			if (
				typeof value === "object" &&
				value !== null &&
				"name" in value &&
				typeof value.name === "string"
			) {
				return value.name;
			}
		}
	} catch {
		// (No remembered workspace: the default is used.)
	}
	return null;
}

export interface RouteOptions {
	readonly location?: Pick<Location, "pathname" | "search" | "hash">;
	readonly replace?: (url: string) => void;
	readonly timeoutMs?: number;
}

/**
 * Send a plain `/ui/...` page to `/ui/w/<workspace>/...` (the workspace this person used last,
 * else `default`, else their first). The page is drawn after two seconds at the latest.
 */
export async function routeToWorkspace(options: RouteOptions = {}): Promise<boolean> {
	const here = options.location ?? window.location;
	const replace = options.replace ?? ((url: string) => window.location.replace(url));
	const pathname = here.pathname;
	if (pathname.startsWith("/ui/w/") || !pathname.startsWith("/ui") || workspaceFreePath(pathname)) {
		return true;
	}
	const rest = pathname.slice("/ui".length) || "/";
	let timer: ReturnType<typeof setTimeout> | undefined;
	const timedOut = new Promise<readonly [string[] | null, string | null]>((resolve) => {
		timer = setTimeout(() => resolve([null, null]), options.timeoutMs ?? 2_000);
	});
	const loaded = Promise.all([readWorkspaces(), readLastWorkspace()]);
	const [names, last] = await Promise.race([loaded, timedOut]);
	if (timer !== undefined) {
		clearTimeout(timer);
	}
	if (names === null || names.length === 0) {
		return true;
	}
	const chosen =
		(last !== null && names.includes(last) ? last : null) ??
		(names.includes("default") ? "default" : (names[0] ?? "default"));
	replace(`/ui/w/${encodeURIComponent(chosen)}${rest}${here.search}${here.hash}`);
	return false;
}
