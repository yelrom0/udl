/**
 * What the web UI remembers (45.6): preferences kept in udl per account (a person's in the
 * hub's database, the owner's beside the browser's session). Read once after signing in, before
 * the menu is drawn; a write shows at once and goes back when udl refuses it.
 *
 * Writes of one key run one at a time: while one is in flight, only the newest value waits and
 * goes next. A failure goes back to the last value udl accepted. A clear (signing out) drops
 * everything an older read or write still had to say.
 */

import { useStore } from "zustand";
import { createStore } from "zustand/vanilla";
import { workspaceFetch } from "../workspace";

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

type Action = { kind: "set"; value: PreferenceValue } | { kind: "forget" };

type PendingOp = Action & {
	gen: number;
	resolve: (ok: boolean) => void;
};

interface KeyQueue {
	running: boolean;
	current: PendingOp | null;
	next: PendingOp | null;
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
	const answer = await workspaceFetch("/session/preferences", { credentials: "same-origin" });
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
	return workspaceFetch(path, {
		method,
		credentials: "same-origin",
		headers,
		...(body === undefined ? {} : { body: JSON.stringify(body) }),
	});
}

let pendingLoad: Promise<void> | null = null;
let generation = 0;
let accepted: Record<string, PreferenceValue> = {};
let activeLoad: { touched: Set<string>; taken: Set<string> } | null = null;
const queues = new Map<string, KeyQueue>();

async function perform(key: string, op: PendingOp, queue: KeyQueue): Promise<boolean> {
	const path = `/session/preferences/${encodeURIComponent(key)}`;
	try {
		const answer =
			op.kind === "set"
				? await write(path, "PUT", { value: op.value })
				: await write(path, "DELETE");
		if (!answer.ok) {
			throw new Error(await messageOf(answer));
		}
		if (op.gen !== generation) {
			return false;
		}
		if (op.kind === "set") {
			accepted[key] = op.value;
		} else {
			delete accepted[key];
		}
		if (activeLoad !== null) {
			activeLoad.taken.add(key);
		}
		const newer = queue.next !== null && queue.next.gen === generation;
		if (!newer) {
			const current = { ...preferences.getState().values };
			if (op.kind === "set") {
				current[key] = op.value;
			} else {
				delete current[key];
			}
			preferences.setState({ values: current, error: null });
		} else if (preferences.getState().error !== null) {
			preferences.setState({ error: null });
		}
		return true;
	} catch (error) {
		if (op.gen !== generation) {
			return false;
		}
		const newer = queue.next !== null && queue.next.gen === generation;
		const message = error instanceof Error ? error.message : String(error);
		if (newer) {
			// (The newest value is still waiting and on screen; its outcome decides what stays.)
			preferences.setState({ error: message });
		} else {
			const current = { ...preferences.getState().values };
			const previous = accepted[key];
			if (previous !== undefined) {
				current[key] = previous;
			} else {
				delete current[key];
			}
			preferences.setState({ values: current, error: message });
		}
		return false;
	}
}

async function drain(key: string, queue: KeyQueue): Promise<void> {
	while (queue.current !== null) {
		const op = queue.current;
		queue.current = null;
		if (op.gen !== generation) {
			op.resolve(false);
		} else {
			const ok = await perform(key, op, queue);
			op.resolve(ok);
		}
		if (queue.current === null && queue.next !== null) {
			queue.current = queue.next;
			queue.next = null;
		}
	}
	queue.running = false;
	queues.delete(key);
}

function enqueue(key: string, gen: number, action: Action): Promise<boolean> {
	return new Promise((resolve) => {
		const op: PendingOp = { ...action, gen, resolve };
		let queue = queues.get(key);
		if (queue === undefined) {
			queue = { running: false, current: null, next: null };
			queues.set(key, queue);
		}
		if (queue.running) {
			if (queue.next !== null) {
				queue.next.resolve(false);
			}
			queue.next = op;
			return;
		}
		queue.running = true;
		queue.current = op;
		void drain(key, queue);
	});
}

export const preferences = createStore<PreferencesState>((set, get) => ({
	values: {},
	error: null,
	loaded: false,

	load: async () => {
		if (get().loaded) {
			return;
		}
		if (pendingLoad !== null) {
			return pendingLoad;
		}
		const mine = generation;
		const loadState = { touched: new Set<string>(), taken: new Set<string>() };
		activeLoad = loadState;
		const mineLoad = (async () => {
			try {
				const values = await read();
				if (mine === generation) {
					const current = get().values;
					const merged: Record<string, PreferenceValue> = { ...values };
					for (const key of loadState.touched) {
						const kept = current[key];
						if (kept !== undefined) {
							merged[key] = kept;
						} else {
							delete merged[key];
						}
					}
					const nextAccepted: Record<string, PreferenceValue> = { ...values };
					for (const key of loadState.taken) {
						const kept = accepted[key];
						if (kept !== undefined) {
							nextAccepted[key] = kept;
						} else {
							delete nextAccepted[key];
						}
					}
					accepted = nextAccepted;
					set({ values: merged, loaded: true, error: null });
				}
			} catch {
				// (A list that cannot be read counts as empty: the menu still works. It stays
				// unloaded so the next page tries again.)
				if (mine === generation) {
					set({ loaded: false });
				}
			} finally {
				if (mine === generation) {
					pendingLoad = null;
					if (activeLoad === loadState) {
						activeLoad = null;
					}
				}
			}
		})();
		pendingLoad = mineLoad;
		return mineLoad;
	},

	set: async (key, value) => {
		const mine = generation;
		const before = get().values;
		if (activeLoad !== null) {
			activeLoad.touched.add(key);
		}
		set({ values: { ...before, [key]: value }, error: null });
		return enqueue(key, mine, { kind: "set", value });
	},

	forget: async (key) => {
		const mine = generation;
		const before = get().values;
		const next = { ...before };
		delete next[key];
		if (activeLoad !== null) {
			activeLoad.touched.add(key);
		}
		set({ values: next, error: null });
		return enqueue(key, mine, { kind: "forget" });
	},

	clearError: () => {
		set({ error: null });
	},

	clear: () => {
		generation += 1;
		pendingLoad = null;
		activeLoad = null;
		accepted = {};
		for (const queue of queues.values()) {
			if (queue.next !== null) {
				queue.next.resolve(false);
				queue.next = null;
			}
		}
		set({ values: {}, error: null, loaded: false });
	},
}));

/** The preferences store, as a hook. */
export const usePreferences = <T>(selector: (state: PreferencesState) => T): T =>
	useStore(preferences, selector);
