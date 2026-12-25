import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import type { Loaded } from "./inbox";

/** How many stores one tab keeps: the pages visited last. */
const MAX = 20;

interface Entry {
	state: unknown;
}

const entries = new Map<string, Entry>();
let workspace = "default";
const watching = new WeakSet<UIContext>();

/** What a shell store says when it is one the kept stores are emptied for. */
interface ShellStore {
	getState?: () => unknown;
	subscribe?: (listener: (state: unknown) => void) => () => void;
}

/** Empty the kept stores when the shell signs out or another person signs in. */
function watchShell(ctx: UIContext): void {
	if (watching.has(ctx)) {
		return;
	}
	watching.add(ctx);
	const stores = ctx.stores as Readonly<Record<string, ShellStore | undefined>>;
	const person = stores.person;
	if (person?.subscribe !== undefined) {
		let was = (person.getState?.() as { id?: string | null } | undefined)?.id ?? null;
		person.subscribe((next) => {
			const now = (next as { id?: string | null } | undefined)?.id ?? null;
			if (now !== was) {
				was = now;
				clearKept();
			}
		});
	}
}

/** Forget every kept store (signing out, another person, another workspace). */
export function clearKept(): void {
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

/** What a kept store had last time, or `initial` when there is none. */
export function peekKept<T>(key: string, initial: T): T {
	return (entries.get(key)?.state as T | undefined) ?? initial;
}

/**
 * A store kept while the tab is open: opened again it draws what it had at once, and reads anew
 * behind it. Events while away only mark it old; they never make it read.
 */
export function openKept<T>(
	ctx: UIContext,
	key: string,
	initial: T,
	make: (start: T) => Loaded<T>,
): Loaded<T> {
	watchShell(ctx);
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
	const outer = createStore<T>(() => entry.state as T);
	let stopped = false;
	const inner = make(entry.state as T);
	const unsubscribe = inner.store.subscribe((next) => {
		if (stopped) {
			return;
		}
		const why = (next as { error?: unknown }).error;
		if (typeof why === "string" && refusal(why)) {
			entry.state = initial;
			outer.setState(initial);
			return;
		}
		entry.state = next;
		outer.setState(next);
	});
	return {
		store: outer,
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
			entry.state = outer.getState();
		},
	};
}

/** Whether a refusal means the person may no longer see what was kept (403, 404, no project). */
function refusal(why: string): boolean {
	return /\b(403|404)\b|not allowed|no project|does not exist|not found|forbidden|isn't available|denied|refused/i.test(
		why,
	);
}
