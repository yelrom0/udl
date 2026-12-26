import { workspaceHref } from "./workspace";

/** The search page's own route (`ctx.navigate`'s path of the page's, without the shell's base). */
export const SEARCH = "/p/orch/search";

/** The page's path in the shell, as an anchor writes it (the shell's own base included). */
function shell(): string {
	return workspaceHref("/ui/p/orch/search");
}

/** The term that asks for a tag: `tag:bug` (29.15). */
export function tagQuery(tag: string): string {
	return `tag:${tag}`;
}

/** The path to a search for `query`, on the plugin's own route (`ctx.navigate`'s). */
export function searchPath(query: string): string {
	const asked = query.trim();
	return asked === "" ? SEARCH : `${SEARCH}?q=${encodeURIComponent(asked)}`;
}

/** The same, as an `href` an anchor takes. */
export function searchHref(query: string): string {
	const asked = query.trim();
	const base = shell();
	return asked === "" ? base : `${base}?q=${encodeURIComponent(asked)}`;
}

/** The query a page's search parameters ask for (the page's `?q=`), or "". */
export function queryOf(search: Readonly<Record<string, string>>): string {
	return (search.q ?? "").trim();
}
