import type { UIContext } from "@udl/ui-sdk";
import { openWorkspace } from "../workspace";

const delays = new Set<() => void>();

/** End any waiting between reads now (a test's own; production waits the interval). */
export function flushReadDelay(): void {
	for (const stop of [...delays]) {
		stop();
	}
}

/** A store's reads, one at a time: ask for one as often as you like, and get one. */
export interface Reads {
	/** Ask for a read. A read already in flight is finished first, and everything asked for
	 * meanwhile is one read after it. Resolves when the read that covers this ask has finished. */
	ask(): Promise<void>;
	/** Stop asking: nothing new starts (a read already in flight is left to finish). */
	stop(): void;
}

/** A read someone is waiting for: the ask's number, and what resolves it. */
interface Waiter {
	readonly asked: number;
	readonly done: () => void;
}

/**
 * `run` one at a time, and once for everything asked while it runs: the shell publishes an event
 * per line a runner streams, and a read per event would read GitHub hundreds of times a minute —
 * and an older answer landing after a newer one would draw the past over the present. One read
 * at a time means the answer on screen is the one last asked for.
 *
 * The first ask starts on a microtask, so a burst of events published together (a dispatch, a
 * replay) is one read rather than one each.
 */
export function coalesced(
	run: () => Promise<void>,
	failed?: (error: unknown) => void,
	waitForVisible = false,
	intervalMs = 2000,
): Reads {
	let stopped = false;
	let busy = false;
	let asked = 0;
	let covered = 0;
	let stopWaiting: (() => void) | null = null;
	let stopDelay: (() => void) | null = null;
	let lastStart: number | null = null;
	const waitBetween = (): Promise<void> =>
		new Promise((resolve) => {
			if (lastStart === null || intervalMs <= 0) {
				resolve();
				return;
			}
			const left = intervalMs - (Date.now() - lastStart);
			if (left <= 0 || stopped) {
				resolve();
				return;
			}
			const timer = setTimeout(() => {
				stopDelay = null;
				delays.delete(stop);
				resolve();
			}, left);
			const stop = (): void => {
				clearTimeout(timer);
				stopDelay = null;
				delays.delete(stop);
				resolve();
			};
			stopDelay = stop;
			delays.add(stop);
		});
	const waiting: Waiter[] = [];
	const waitUntilVisible = (): Promise<void> =>
		new Promise((resolve) => {
			if (typeof document === "undefined" || document.visibilityState !== "hidden" || stopped) {
				resolve();
				return;
			}
			const check = (): void => {
				if (document.visibilityState !== "hidden") {
					done();
				}
			};
			const done = (): void => {
				document.removeEventListener("visibilitychange", check);
				stopWaiting = null;
				resolve();
			};
			stopWaiting = done;
			document.addEventListener("visibilitychange", check);
		});
	const loop = async (): Promise<void> => {
		try {
			while (!stopped && covered < asked) {
				if (waitForVisible) {
					await waitUntilVisible();
					if (stopped) {
						break;
					}
				}
				await waitBetween();
				if (stopped) {
					break;
				}
				// (Everything asked for before this read starts is what it answers.)
				const upto = asked;
				lastStart = Date.now();
				try {
					await run();
				} catch (error) {
					// (A read that fails says so where it is drawn; it must not also be an
					// unhandled rejection, and it must not stop the next read.)
					failed?.(error);
				}
				covered = upto;
				for (const waiter of waiting.filter((one) => one.asked <= covered)) {
					waiter.done();
				}
				waiting.splice(0, waiting.length, ...waiting.filter((one) => one.asked > covered));
			}
		} finally {
			busy = false;
			// (Asked for, but never read: stopped first. Nothing waits on it forever.)
			for (const waiter of waiting.splice(0)) {
				waiter.done();
			}
		}
	};
	const ask = (): Promise<void> => {
		if (stopped) {
			return Promise.resolve();
		}
		asked += 1;
		const done = new Promise<void>((resolve) => {
			waiting.push({ asked, done: resolve });
		});
		if (!busy) {
			busy = true;
			void Promise.resolve().then(loop);
		}
		return done;
	};
	return {
		ask,
		stop: () => {
			stopped = true;
			stopWaiting?.();
			stopDelay?.();
		},
	};
}

/** Whether `resource` belongs to `project` (project-wide resources, or one outside any project). */
function inProject(resource: string, project: string): boolean {
	if (resource === `project:${project}` || resource.startsWith(`feature:${project}/`)) {
		return true;
	}
	return (
		resource === "workspace" ||
		resource.startsWith("agent:") ||
		resource.startsWith("host:") ||
		resource.startsWith("account:") ||
		resource.startsWith("ai:")
	);
}

/** What a store subscribes with: each pattern, one subscription, its callback. */
export function on(ctx: UIContext, patterns: readonly string[], heard: () => void): (() => void)[] {
	return patterns.map((pattern) => ctx.events.subscribe(pattern, heard));
}

/** Subscribe to the record kinds a store draws: a change in its project (or the workspace's own
 * kinds) reads it again; a wildcard notice (reconnected or lagged) reads it again too. */
export function onChanges(
	ctx: UIContext,
	kinds: readonly string[],
	project: () => string,
	heard: () => void,
): () => void {
	const here = openWorkspace();
	return ctx.changes(kinds, (change) => {
		if (change.kind === "*") {
			heard();
			return;
		}
		if (change.workspace !== "*" && change.workspace !== here) {
			return;
		}
		const wanted = project();
		if (wanted !== "" && !inProject(change.resource, wanted)) {
			return;
		}
		heard();
	});
}

/** What `read` answers, or `undefined` when it refused: a read beside a page's own must not
 * take the page down with it. */
export async function orNone<T>(read: Promise<T>): Promise<T | undefined> {
	try {
		return await read;
	} catch {
		return undefined;
	}
}

/** The live connection's state, when it is one (`live`, `connecting`, `offline`). */
function connectionOf(state: unknown): string | null {
	if (typeof state !== "object" || state === null || !("connection" in state)) {
		return null;
	}
	const connection = state.connection;
	return typeof connection === "string" ? connection : null;
}

/**
 * Call `ask` once when the page's live connection is live again after a break (it was live, went
 * away, and came back): what was missed while it was away has to be read again. The first time it
 * opens is not a break: the store's first read already covers it.
 */
export function whenLiveBack(ctx: UIContext, ask: () => void): () => void {
	const live = ctx.stores.live;
	if (live === undefined) {
		return () => {};
	}
	let wasLive = connectionOf(live.getState()) === "live";
	let away = false;
	return live.subscribe((state) => {
		const connection = connectionOf(state);
		if (connection === "live") {
			if (wasLive && away) {
				ask();
			}
			wasLive = true;
			away = false;
			return;
		}
		if (wasLive) {
			away = true;
		}
	});
}
