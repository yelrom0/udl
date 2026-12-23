/**
 * The board's filters, kept in the URL (29.4): a filter is a page someone can send, and coming
 * back to the board from a task keeps the state and the text they were looking at.
 */

import { isState, type State } from "./states";

/** Which of the board's two views is drawn: today's panes, or the board by state (45.1). */
export type BoardView = "panes" | "states";

/** What narrows the board: the states it shows, text in a task's title, and which view. */
export interface Filters {
	readonly states: readonly State[];
	readonly text: string;
	readonly view: BoardView;
}

/** The board's own route (`ctx.navigate`'s path of the page's, without the shell's base). */
export const BOARD = "/p/orch/board";

/** The states a query names: `states=` is a comma-separated list, and `state=` still works. */
function statesOf(search: Readonly<Record<string, string>>): State[] {
	const raw = search.states !== undefined ? search.states : (search.state ?? "");
	const found: State[] = [];
	for (const part of raw.split(",")) {
		const value = part.trim();
		if (value !== "" && isState(value) && !found.includes(value)) {
			found.push(value);
		}
	}
	return found;
}

/** What the query says: the filters, and defaults for what it does not name. */
export function filtersOf(search: Readonly<Record<string, string>>): Filters {
	return {
		states: statesOf(search),
		text: search.text ?? "",
		view: search.view === "states" ? "states" : "panes",
	};
}

/** A filter's value in the query; the empty string leaves it out. */
function queryValue(filters: Filters): Record<string, string> {
	return {
		states: filters.states.join(","),
		text: filters.text,
		view: filters.view === "panes" ? "" : filters.view,
	};
}

/**
 * The board's path with a filter changed: a value that is cleared leaves the query, and a query
 * with nothing left is the path alone. A parameter the filters do not know — the project the
 * board was opened on (29.13) — is carried through, so changing a filter does not change which
 * project is drawn. The old `state=` is replaced by `states=` when a filter changes.
 */
export function filterPath(
	path: string,
	search: Readonly<Record<string, string>>,
	change: Partial<Filters>,
): string {
	const next: Filters = { ...filtersOf(search), ...change };
	const values: Record<string, string> = queryValue(next);
	const known = new Set(["states", "state", "text", "view"]);
	for (const [key, value] of Object.entries(search)) {
		if (!known.has(key)) {
			values[key] = value;
		}
	}
	const query = new URLSearchParams();
	for (const [key, value] of Object.entries(values)) {
		if (value !== "") {
			query.set(key, value);
		}
	}
	const written = query.toString();
	return written === "" ? path : `${path}?${written}`;
}
