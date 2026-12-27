/** The workspace in this page's address, when it has one. */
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

/** The address prefix of the page (`/ui` or `/ui/w/<name>`). */
export function basePath(): string {
	const match = /^(\/ui(?:\/w\/[^/]+)?)(?:\/|$)/.exec(window.location.pathname);
	return match?.[1] ?? "/ui";
}

/** The workspace the page is showing (`default` when its address has none). */
export function openWorkspace(): string {
	return workspaceFromLocation() ?? "default";
}

/** `base` for `default` (where what is already stored counts), a workspace-scoped key otherwise. */
export function scopedKey(base: string): string {
	const workspace = workspaceFromLocation();
	return workspace === null || workspace === "default" ? base : `${base}:${workspace}`;
}

/** The address of one agent session's page under `/ui`. */
export function agentSessionPath(agent: string, session: string): string {
	return `/ui/p/orch/agents/${encodeURIComponent(agent)}?session=${encodeURIComponent(session)}`;
}

/** The page's path without the shell's base (`/ui` or `/ui/w/<name>`), as `ctx.navigate` takes it. */
export function pagePath(): string {
	const stripped = window.location.pathname.replace(/^\/ui(?:\/w\/[^/]+)?/, "");
	return stripped === "" ? "/" : stripped;
}

/** The page's address for a path under `/ui`, keeping the workspace in the page's address. */
export function workspaceHref(path: string): string {
	const workspace = workspaceFromLocation();
	if (workspace === null) {
		return path;
	}
	return path.replace(/^\/ui(?=\/)/, `/ui/w/${encodeURIComponent(workspace)}`);
}

/** The page's address for `path` (like `/p/orch/merge`) in a named workspace (a link to another
 * one, 45.17). */
export function workspaceHrefIn(workspace: string, path: string): string {
	return `/ui/w/${encodeURIComponent(workspace)}${path}`;
}

/** A link into a workspace that always names its project when it has one (45.39): another
 * workspace's number of projects is not this one's. */
export function workspaceProjectHref(workspace: string, path: string, project: string): string {
	const href = workspaceHrefIn(workspace, path);
	if (project === "") {
		return href;
	}
	const [base = href, hash = ""] = href.split("#");
	const query = `?project=${encodeURIComponent(project)}`;
	const joined = `${base}${base.includes("?") ? "&" : "?"}${query.slice(1)}`;
	return hash === "" ? joined : `${joined}#${hash}`;
}
