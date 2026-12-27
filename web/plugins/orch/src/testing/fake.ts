import type { ChangeNotice, JsonObject, JsonValue, UIContext } from "@udl/ui-sdk";
import { flushReadDelay } from "../stores/once";

/** What a fake call answers: the operation's name and request, and what udl would say. */
export type Answer = (name: string, request: JsonObject) => JsonValue | Promise<JsonValue>;

/** A listener the fake event source keeps. */
interface Listener {
	readonly filter: string | JsonObject;
	readonly heard: (event: JsonObject) => void;
}

/** A listener the fake change source keeps. */
interface ChangeListener {
	readonly kinds: readonly string[];
	readonly heard: (change: ChangeNotice) => void;
}

/** A fake `UIContext`: its calls recorded, and its events publishable, for a store's tests. */
export interface Fake {
	ctx: UIContext;
	readonly calls: { name: string; request: JsonObject; workspace?: string }[];
	/** Where a page navigated to, in order (a filter written into the URL). */
	navigations: string[];
	/** What a page said in a toast, in order (a refusal, and why). */
	toasts: { message: string; kind: string }[];
	/** What a page asked before doing something (`stack on #N?`). */
	asked: string[];
	/** The counts the code under test put on the nav, in order. */
	navCounts: { route: string; count: number | null }[];
	/** What `confirm` answers from now on. */
	yes: boolean;
	/** The panels opened and closed through the context (66.4). */
	openedPanels: string[];
	closedPanels: string[];
	emit(type: string, data?: JsonObject): void;
	emitChange(kind: string, resource?: string, workspace?: string): void;
	listeners(): number;
	changeListeners(): number;
	/** Where the page's live connection is now (`live`, `connecting`, `offline`). */
	setConnection(connection: string): void;
}

/** The field `path` names in `event`, following its dots (`data.agent`). */
function valueAt(event: JsonObject, path: string): JsonValue | undefined {
	let found: JsonValue = event;
	for (const step of path.split(".")) {
		if (typeof found !== "object" || found === null || Array.isArray(found)) {
			return undefined;
		}
		found = found[step] ?? null;
	}
	return found;
}

/** Whether `event` is one `filter` asks for: a type (a `prefix*`, or `*`), or its fields. */
export function matches(filter: string | JsonObject, event: JsonObject): boolean {
	if (typeof filter === "string") {
		if (filter === "*") {
			return true;
		}
		const type = event.type;
		if (typeof type !== "string") {
			return false;
		}
		return filter.endsWith("*") ? type.startsWith(filter.slice(0, -1)) : filter === type;
	}
	return Object.entries(filter).every(
		([path, wanted]) => JSON.stringify(wanted ?? null) === JSON.stringify(valueAt(event, path)),
	);
}

/** A fake context whose `call` answers through `answer`, and whose events a test publishes. */
export function fakeCtx(answer: Answer): Fake {
	const calls: { name: string; request: JsonObject; workspace?: string }[] = [];
	const kept = new Set<Listener>();
	const changed = new Set<ChangeListener>();
	let liveState: { connection: string } = { connection: "live" };
	let away = false;
	const liveListeners = new Set<(state: { connection: string }) => void>();
	const fake: Fake = {
		// (Filled in below, so the context's own callbacks can push onto these.)
		ctx: undefined as unknown as UIContext,
		calls,
		navigations: [],
		toasts: [],
		asked: [],
		navCounts: [],
		yes: true,
		openedPanels: [],
		closedPanels: [],
		emit(type, data) {
			const event: JsonObject = { type, data: data ?? {} };
			for (const listener of [...kept]) {
				if (matches(listener.filter, event)) {
					listener.heard(event);
				}
			}
		},
		listeners: () => kept.size,
		emitChange(kind, resource = "project:udl", workspace = "default") {
			const notice: ChangeNotice = { workspace, kind, resource };
			for (const listener of [...changed]) {
				if (
					kind === "*" ||
					workspace === "*" ||
					listener.kinds.includes(kind) ||
					listener.kinds.includes("*")
				) {
					listener.heard(notice);
				}
			}
		},
		changeListeners: () => changed.size,
		setConnection(connection) {
			if (connection === "live") {
				const back = away;
				away = false;
				liveState = { connection };
				for (const listener of [...liveListeners]) {
					listener(liveState);
				}
				if (back) {
					fake.emitChange("*", "*", "*");
				}
				return;
			}
			if (liveState.connection === "live") {
				away = true;
			}
			liveState = { connection };
			for (const listener of [...liveListeners]) {
				listener(liveState);
			}
		},
	};
	fake.ctx = {
		api: null,
		call: async (name, request) => {
			const body = request ?? {};
			calls.push({ name, request: body });
			const value = await answer(name, body);
			if (
				name === "orch_list_projects" &&
				(value === undefined ||
					(typeof value === "object" &&
						value !== null &&
						!Array.isArray(value) &&
						!Array.isArray((value as JsonObject).projects)))
			) {
				// (Every page that works in a project asks for the visible ones first: tests that
				// do not care about the menu get one project, named as the samples are.)
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			return value;
		},
		callIn: async (workspace, name, request) => {
			const body = request ?? {};
			calls.push({ name, request: body, workspace });
			return answer(name, body);
		},
		events: {
			subscribe(filter, callback) {
				const listener: Listener = { filter, heard: callback };
				kept.add(listener);
				return () => {
					kept.delete(listener);
				};
			},
		},
		changes: (kinds, callback) => {
			const listener: ChangeListener = { kinds, heard: callback };
			changed.add(listener);
			return () => {
				changed.delete(listener);
			};
		},
		theme: { mode: "light", name: "light", tokens: {}, onChange: () => () => {} },
		stores: {
			live: {
				getState: () => liveState,
				subscribe: (listener) => {
					const one = listener as (state: { connection: string }) => void;
					liveListeners.add(one);
					return () => {
						liveListeners.delete(one);
					};
				},
			},
		},
		navigate: (to) => {
			fake.navigations.push(to);
		},
		lastAddress: () => null,
		cameFrom: () => null,
		remember: () => {},
		setNavCount: (route, count) => {
			fake.navCounts.push({ route, count });
		},
		toast: (message, kind) => {
			fake.toasts.push({ message, kind: kind ?? "info" });
		},
		confirm: async (question) => {
			fake.asked.push(question);
			return fake.yes;
		},
		openPanel: (key) => {
			fake.openedPanels.push(key);
		},
		closePanel: (key) => {
			fake.closedPanels.push(key);
		},
		plugin: { name: "orch", version: "0.1.0", baseUrl: "/ui/plugins/orch/" },
	};
	return fake;
}

/** Wait for the promises a store started to settle (its load is not awaited by its maker). */
export async function settle(): Promise<void> {
	const timer = setTimeout as unknown as { clock?: unknown };
	await new Promise((done) => setTimeout(done, 0));
	if (timer.clock === undefined) {
		flushReadDelay();
	}
	await new Promise((done) => setTimeout(done, 0));
}
