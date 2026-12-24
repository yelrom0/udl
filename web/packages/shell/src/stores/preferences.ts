/**
 * What the web UI remembers (45.6): preferences kept in udl per account (a person's in the
 * hub's database, the owner's beside the browser's session). Read once after signing in, before
 * the menu is drawn; a write shows at once and goes back when udl refuses it.
 */

import { useStore } from "zustand";
import { createStore } from "zustand/vanilla";

export type PreferenceValue = Record<string, unknown>;

interface PreferencesState {
	values: Record<string, PreferenceValue>;
	error: string | null;
	loaded: boolean;
	load: () => Promise<void>;
	set: (key: string, value: PreferenceValue) => Promise<boolean>;
	forget: (key: string) => Promise<boolean>;
	clearError: () => void;
	clear: () => void;
}

function isObject(value: unknown): value is Record<string, unknown> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

async function messageOf(answer: Response): Promise<string> {
	try {
		const body: unknown = await answer.json();
		if (isObject(body)) {
			if (typeof body.message === "string") {
				return body.message;
			}
			if (typeof body.detail === "string") {
				return body.detail;
			}
		}
	} catch {
		// (No body, or not JSON: the status is all udl said.)
	}
	return `udl answered ${answer.status}`;
}

async function read(): Promise<Record<string, PreferenceValue>> {
	const answer = await fetch("/session/preferences", { credentials: "same-origin" });
	if (!answer.ok) {
		throw new Error(await messageOf(answer));
	}
	const body: unknown = await answer.json();
	if (!isObject(body)) {
		throw new Error("udl gave an unexpected answer (preferences)");
	}
	const values: Record<string, PreferenceValue> = {};
	for (const [key, value] of Object.entries(body)) {
		if (!isObject(value)) {
			throw new Error("udl gave an unexpected answer (preference value)");
		}
		values[key] = value;
	}
	return values;
}

async function write(path: string, method: "PUT" | "DELETE", body?: unknown): Promise<Response> {
	const headers: Record<string, string> = { "X-UDL-CSRF": "1" };
	if (body !== undefined) {
		headers["Content-Type"] = "application/json";
	}
	return fetch(path, {
		method,
		credentials: "same-origin",
		headers,
		...(body === undefined ? {} : { body: JSON.stringify(body) }),
	});
}

let pending: Promise<void> | null = null;
let generation = 0;

export const preferences = createStore<PreferencesState>((set, get) => ({
	values: {},
	error: null,
	loaded: false,

	load: async () => {
		if (get().loaded) {
			return;
		}
		if (pending !== null) {
			return pending;
		}
		const mine = generation;
		pending = (async () => {
			try {
				const values = await read();
				if (mine === generation) {
					set({ values, loaded: true, error: null });
				}
			} catch {
				// (A list that cannot be read counts as empty: the menu still works.)
				if (mine === generation) {
					set({ values: {}, loaded: true, error: null });
				}
			} finally {
				pending = null;
			}
		})();
		return pending;
	},

	set: async (key, value) => {
		const before = get().values;
		const had = Object.hasOwn(before, key);
		const previous = before[key];
		set({ values: { ...before, [key]: value }, error: null });
		try {
			const answer = await write(`/session/preferences/${encodeURIComponent(key)}`, "PUT", {
				value,
			});
			if (!answer.ok) {
				throw new Error(await messageOf(answer));
			}
			return true;
		} catch (error) {
			const current = { ...get().values };
			if (had && previous !== undefined) {
				current[key] = previous;
			} else {
				delete current[key];
			}
			set({
				values: current,
				error: error instanceof Error ? error.message : String(error),
			});
			return false;
		}
	},

	forget: async (key) => {
		const before = get().values;
		const had = Object.hasOwn(before, key);
		const previous = before[key];
		const next = { ...before };
		delete next[key];
		set({ values: next, error: null });
		try {
			const answer = await write(`/session/preferences/${encodeURIComponent(key)}`, "DELETE");
			if (!answer.ok) {
				throw new Error(await messageOf(answer));
			}
			return true;
		} catch (error) {
			const current = { ...get().values };
			if (had && previous !== undefined) {
				current[key] = previous;
			}
			set({
				values: current,
				error: error instanceof Error ? error.message : String(error),
			});
			return false;
		}
	},

	clearError: () => {
		set({ error: null });
	},

	clear: () => {
		generation += 1;
		pending = null;
		set({ values: {}, error: null, loaded: false });
	},
}));

/** The preferences store, as a hook. */
export const usePreferences = <T>(selector: (state: PreferencesState) => T): T =>
	useStore(preferences, selector);
