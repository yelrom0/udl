/**
 * What a plugin's `ctx.changes` is: the record changes the page's live connection brings, handed
 * to whoever asked for the kinds they draw. The connection is one; each plugin's `subscribe` is
 * a listener on it.
 */

import type { ChangeNotice, ChangesSource } from "@udl/ui-sdk";
import { isJsonObject } from "@udl/ui-sdk";
import { useEffect, useRef } from "react";

/** A listener: the kinds it asked for, and what to call. */
interface Listener {
	readonly kinds: ReadonlySet<string>;
	readonly heard: (change: ChangeNotice) => void;
}

const listeners = new Set<Listener>();

/** The notice that means "read everything again" (a reconnection or a lagged stream). */
const RELOAD: ChangeNotice = { workspace: "*", kind: "*", resource: "*" };

/** Hand `change` to every listener whose kinds match it. */
export function publishChange(change: unknown): void {
	if (!isJsonObject(change)) {
		return;
	}
	const { workspace, kind, resource } = change;
	if (typeof workspace !== "string" || typeof kind !== "string" || typeof resource !== "string") {
		return;
	}
	const notice: ChangeNotice = { workspace, kind, resource };
	for (const listener of [...listeners]) {
		if (kind !== "*" && !listener.kinds.has(kind) && !listener.kinds.has("*")) {
			continue;
		}
		try {
			listener.heard(notice);
		} catch {
			// (One plugin's listener failing is not another's.)
		}
	}
}

/** Tell every listener to read again: the stream came back or said it lagged. */
export function publishChangeReload(): void {
	for (const listener of [...listeners]) {
		try {
			listener.heard(RELOAD);
		} catch {
			// (One plugin's listener failing is not another's.)
		}
	}
}

/** The page's one change source, as every plugin's `ctx.changes` is. */
export function changesOf(): ChangesSource {
	return (kinds, callback) => {
		const listener: Listener = { kinds: new Set(kinds), heard: callback };
		listeners.add(listener);
		return () => {
			listeners.delete(listener);
		};
	};
}

/** Forget every listener (a page that signs out, and a test's own page). */
export function forgetChangeListeners(): void {
	listeners.clear();
}

/** Follow record changes for `kinds` in a shell component (the page's live connection). */
export function useChanges(kinds: readonly string[], heard: (change: ChangeNotice) => void): void {
	const latest = useRef(heard);
	latest.current = heard;
	const key = kinds.join("\u0000");
	useEffect(() => {
		if (key.length === 0) {
			return undefined;
		}
		// (The kinds are what matters; a fresh array with the same names is the same list.)
		const names = key.split("\u0000");
		return changesOf()(names, (change) => {
			latest.current(change);
		});
	}, [key]);
}
