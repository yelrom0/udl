import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import type { Loaded } from "./inbox";
import { on } from "./once";

/** How many stores one tab keeps: the pages visited last. */
const MAX = 20;

interface Entry {
	state: unknown;
	old: boolean;
	unsubscribes: (() => void)[];
}

const entries = new Map<string, Entry>();
let workspace = "default";

/** Forget every kept store (signing out, another person, another workspace). */
export function clearKept(): void {
	for (const entry of entries.values()) {
		for (const unsubscribe of entry.unsubscribes) {
			unsubscribe();
		}
	}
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

/** Whether an event moved a kept store while its page was away. */
export function isKeptOld(key: string): boolean {
	return entries.get(key)?.old ?? false;
}

/**
 * A store kept while the tab is open: opened again it draws what it had at once, and reads anew
 * behind it. Events while away only mark it old; they never make it read.
 */
export function openKept<T>(
	ctx: UIContext,
	key: string,
	initial: T,
	make: () => Loaded<T>,
	watched: readonly string[] = [],
): Loaded<T> {
	const known = entries.get(key);
	if (known) {
		// (Touched: the least recently visited goes first.)
		entries.delete(key);
		entries.set(key, known);
	}
	const entry: Entry = known ?? {
		state: initial,
		old: false,
		unsubscribes: on(ctx, watched, () => {
			entry.old = true;
		}),
	};
	if (!known) {
		entries.set(key, entry);
		while (entries.size > MAX) {
			const oldest = entries.keys().next().value;
			if (oldest === undefined || oldest === key) {
				break;
			}
			const gone = entries.get(oldest);
			for (const unsubscribe of gone?.unsubscribes ?? []) {
				unsubscribe();
			}
			entries.delete(oldest);
		}
	}
	const outer = createStore<T>(() => entry.state as T);
	let stopped = false;
	const inner = make();
	const unsubscribe = inner.store.subscribe((next) => {
		if (!stopped) {
			entry.state = next;
			entry.old = false;
			outer.setState(next);
		}
	});
	return {
		store: outer,
		refresh: async () => {
			await inner.refresh();
			entry.old = false;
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
