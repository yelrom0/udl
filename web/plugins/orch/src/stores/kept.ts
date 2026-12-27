import type { UIContext } from "@udl/ui-sdk";
import { scopedKey } from "../workspace";
import type { Loaded } from "./inbox";

const MODELS_CACHE = "udl-comment-models:";

/** The names this browser kept for `@` in one project, or null when it has none. */
export function cachedModelNames(project: string): readonly string[] | null {
	try {
		const raw = localStorage.getItem(scopedKey(`${MODELS_CACHE}${project}`));
		if (raw === null) return null;
		const names: unknown = JSON.parse(raw);
		return Array.isArray(names) && names.every((one) => typeof one === "string")
			? (names as readonly string[])
			: null;
	} catch {
		return null;
	}
}

/** Keep the names of `models` for `@` in one project. */
export function rememberModelNames(project: string, models: readonly { name: string }[]): void {
	try {
		localStorage.setItem(
			scopedKey(`${MODELS_CACHE}${project}`),
			JSON.stringify(models.map((one) => one.name)),
		);
	} catch {
		// (Private mode: no cache.)
	}
}

/** Forget every project's kept model names (when a known person signs out or changes). */
function forgetModelCaches(): void {
	try {
		for (const key of Object.keys(localStorage)) {
			if (key.includes(MODELS_CACHE)) localStorage.removeItem(key);
		}
	} catch {
		// (Private mode: nothing to forget.)
	}
}

/** How many stores one tab keeps: the pages visited last. */
const MAX = 20;

interface Entry {
	state: unknown;
}

const entries = new Map<string, Entry>();
let workspace = "default";
const watching = new WeakSet<UIContext>();

/** A store opened by hovering a link, stopped after a while unless its page takes it over. */
interface Warm {
	readonly loaded: Loaded<unknown>;
	readonly timer: ReturnType<typeof setTimeout>;
}

const warm = new Map<string, Warm>();

/** Whether `value` is a shell store's state carrying a person's `id`. */
function hasId(value: unknown): value is { id: unknown } {
	return typeof value === "object" && value !== null && "id" in value;
}

/** Whether a kept store's state says the page was refused. */
function isRefused(value: unknown): boolean {
	return (
		typeof value === "object" && value !== null && "refused" in value && value.refused === true
	);
}

/** The id in a person store's state, or null when there is none. */
function idOf(value: unknown): string | null {
	if (!hasId(value) || typeof value.id !== "string") {
		return null;
	}
	return value.id;
}

/** Empty the kept stores and names when a known person signs out or becomes another one. */
export function watchShell(ctx: UIContext): void {
	if (watching.has(ctx)) {
		return;
	}
	watching.add(ctx);
	const person = ctx.stores.person;
	if (person !== undefined) {
		let was = idOf(person.getState());
		person.subscribe((next) => {
			const now = idOf(next);
			if (now === was) {
				return;
			}
			const previous = was;
			was = now;
			// (A person arriving late on a new page is not a sign-out: keep what this browser had.)
			if (previous !== null) {
				clearKept();
				forgetModelCaches();
			}
		});
	}
}

/** Forget every kept store (signing out, another person, another workspace). */
export function clearKept(): void {
	for (const held of warm.values()) {
		clearTimeout(held.timer);
		held.loaded.stop();
	}
	warm.clear();
	entries.clear();
}

/** Tell the kept stores which workspace the tab is in; another workspace leaves nothing behind. */
export function setKeptWorkspace(next: string): void {
	if (next !== workspace) {
		workspace = next;
		clearKept();
	}
}

/** How many stores are kept. */
export function keptCount(): number {
	return entries.size;
}

/** The keys of the kept stores, oldest visit first. */
export function keptKeys(): string[] {
	return [...entries.keys()];
}

/** What a kept store had last time, or `initial` when there is none or it is another workspace's. */
export function peekKept<T>(key: string, initial: T, inWorkspace = workspace): T {
	if (inWorkspace !== workspace) {
		return initial;
	}
	return (entries.get(key)?.state as T | undefined) ?? initial;
}

/**
 * A store kept while the tab is open: opened again it starts from what it had and reads anew
 * behind it; a refusal empties what was kept, a network failure keeps it with its message.
 */
export function openKept<T>(
	ctx: UIContext,
	key: string,
	initial: T,
	make: (start: T) => Loaded<T>,
): Loaded<T> {
	watchShell(ctx);
	const warmed = warm.get(key);
	if (warmed !== undefined) {
		warm.delete(key);
		clearTimeout(warmed.timer);
		const known = entries.get(key);
		if (known !== undefined) {
			// (Touched: the least recently visited goes first.)
			entries.delete(key);
			entries.set(key, known);
		}
		return warmed.loaded as Loaded<T>;
	}
	const known = entries.get(key);
	if (known) {
		// (Touched: the least recently visited goes first.)
		entries.delete(key);
		entries.set(key, known);
	}
	const entry: Entry = known ?? { state: initial };
	if (!known) {
		entries.set(key, entry);
		while (entries.size > MAX) {
			const oldest = entries.keys().next().value;
			if (oldest === undefined || oldest === key) {
				break;
			}
			entries.delete(oldest);
		}
	}
	let stopped = false;
	const inner = make(entry.state as T);
	const unsubscribe = inner.store.subscribe((next) => {
		if (stopped) {
			return;
		}
		if (isRefused(next)) {
			entry.state = initial;
			return;
		}
		entry.state = next;
	});
	return {
		store: inner.store,
		refresh: async () => {
			await inner.refresh();
		},
		stop: () => {
			if (stopped) {
				return;
			}
			stopped = true;
			unsubscribe();
			inner.stop();
			const last = inner.store.getState();
			entry.state = isRefused(last) ? initial : last;
		},
	};
}

/**
 * Open a page's store before the person clicks it, so the click finds it warm. Nothing happens
 * when the store is already kept or warm; otherwise it is opened and stopped after `hold` ms,
 * with what it had still kept.
 */
export function warmKept<T>(
	ctx: UIContext,
	key: string,
	initial: T,
	make: (start: T) => Loaded<T>,
	hold = 10_000,
): void {
	if (entries.has(key) || warm.has(key)) {
		return;
	}
	const loaded = openKept(ctx, key, initial, make);
	const timer = setTimeout(() => {
		warm.delete(key);
		loaded.stop();
	}, hold);
	warm.set(key, { loaded: loaded as Loaded<unknown>, timer });
}
