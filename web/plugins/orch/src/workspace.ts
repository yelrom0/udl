/** The workspace in this page's address, when it has one. */
export function workspaceFromLocation(): string | null {
	const match = /^\/ui\/w\/([^/]+)(?:\/|$)/.exec(window.location.pathname);
	const name = match?.[1];
	return name === undefined ? null : decodeURIComponent(name);
}

/** `base` for `default` (where what is already stored counts), a workspace-scoped key otherwise. */
export function scopedKey(base: string): string {
	const workspace = workspaceFromLocation();
	return workspace === null || workspace === "default" ? base : `${base}:${workspace}`;
}
