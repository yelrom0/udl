/**
 * What a reader folded, kept per page in the browser's own store (29.14): a page remembers its
 * folded sections for that viewer, and comes back folded when they return. Every read and write
 * is wrapped, as the shell does: a store that refuses (private mode, a full disk) leaves the
 * page open rather than failing it.
 */

/** Where the folds are kept. */
const KEY = "udl.orch.folded";

/** What is stored: each page's folded sections, by id. */
type Stored = Record<string, readonly string[]>;

const listeners = new Set<() => void>();

function readAll(): Stored {
	try {
		const text = localStorage.getItem(KEY);
		if (text === null) {
			return {};
		}
		const parsed: unknown = JSON.parse(text);
		if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
			return {};
		}
		const all: Stored = {};
		for (const [page, ids] of Object.entries(parsed as Record<string, unknown>)) {
			if (Array.isArray(ids)) {
				all[page] = ids.filter((id): id is string => typeof id === "string");
			}
		}
		return all;
	} catch {
		return {};
	}
}

function writeAll(all: Stored): void {
	try {
		localStorage.setItem(KEY, JSON.stringify(all));
	} catch {
		// (A store that refuses keeps the page open; the fold lives only until the next draw.)
	}
}

function tell(): void {
	for (const listener of listeners) {
		listener();
	}
}

/** The sections of `page` the reader has folded. */
export function foldedOf(page: string): ReadonlySet<string> {
	return new Set(readAll()[page] ?? []);
}

/** Fold `id` on `page`. */
export function fold(page: string, id: string): void {
	const all = readAll();
	const folded = new Set(all[page] ?? []);
	if (folded.has(id)) {
		return;
	}
	folded.add(id);
	writeAll({ ...all, [page]: [...folded] });
	tell();
}

/** Unfold `id` on `page` (nothing happens when it was not folded). */
export function unfold(page: string, id: string): void {
	const all = readAll();
	const folded = new Set(all[page] ?? []);
	if (!folded.delete(id)) {
		return;
	}
	writeAll({ ...all, [page]: [...folded] });
	tell();
}

/** Fold `id` when it is open, unfold it when it is folded; says which it now is. */
export function toggleFold(page: string, id: string): boolean {
	const folded = foldedOf(page).has(id);
	if (folded) {
		unfold(page, id);
	} else {
		fold(page, id);
	}
	return !folded;
}

/** Be told when a fold changes; the answer stops it. */
export function subscribeFold(listener: () => void): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}
