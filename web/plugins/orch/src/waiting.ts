/**
 * What waits on the person across every workspace they may open (45.17): the bell's own read.
 * Each workspace answers for itself (`orch_waiting`) with its own `X-UDL-Workspace`; the open
 * one is read again on its live events, the others every ten minutes while the tab is visible
 * and when it becomes visible again. A workspace without the orchestrator is left out; one
 * that fails says "couldn't be read" and the others still count.
 */

import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { useEffect, useMemo, useState, useSyncExternalStore } from "react";
import { chatHash } from "./chatLink";
import { asArray, asObject, asText, isRefusal, messageOf } from "./json";
import { coalesced } from "./stores/once";
import { openWorkspace, workspaceProjectHref } from "./workspace";

export { openWorkspace };

/** One thing that waits, in its workspace. */
export interface WaitingLine {
	readonly workspace: string;
	readonly kind: string;
	readonly key: string;
	readonly title: string;
	readonly project: string;
	readonly blocking: boolean;
	readonly since: string | null;
	readonly task: string | null;
	readonly owner_kind?: string | null;
}

/** What the bell reads: every line, the workspaces that failed, and the workspaces asked. */
export interface WaitingState {
	readonly lines: readonly WaitingLine[];
	readonly failed: readonly string[];
	readonly workspaces: readonly string[];
	readonly loaded: boolean;
}

/** The kinds with an icon and a page of their own (45.28, 45.36). */
const OWN_ICON: ReadonlySet<string> = new Set(["question", "action"]);

/** Whether a kind is the bell's and the inbox's (45.42): every one without an icon of its own, so
 * one that udl sends later shows there until it gets an icon. */
export function isNotification(kind: string): boolean {
	return !OWN_ICON.has(kind);
}

/** Before the first answer. */
export const NO_WAITING: WaitingState = {
	lines: [],
	failed: [],
	workspaces: [],
	loaded: false,
};

let shared: WaitingState = NO_WAITING;
const sharedListeners = new Set<() => void>();

/** What the bell has read, for the pages to draw (45.41); null when the bell is gone. */
export function shareWaiting(state: WaitingState | null): void {
	shared = state ?? NO_WAITING;
	for (const listener of [...sharedListeners]) {
		listener();
	}
}

/** What the bell has read last, without a read of the page's own. */
export function useWaitingEverywhere(): WaitingState {
	const current = (): WaitingState => shared;
	return useSyncExternalStore(
		(listener) => {
			sharedListeners.add(listener);
			return () => {
				sharedListeners.delete(listener);
			};
		},
		current,
		current,
	);
}

/** What changes what waits on a person (the inbox's own list, 28.4/28.5). */
const KINDS: readonly string[] = [
	"orch_project",
	"orch_feature",
	"orch_task",
	"orch_link",
	"orch_action",
	"orch_question",
	"orch_message",
	"orch_note",
	"orch_agent",
	"orch_agent_session",
	"orch_state_change",
	"orch_wait",
	"orch_chat_permission",
];

const localListeners = new Set<() => void>();
const localStateListeners = new Set<() => void>();

/** Lines a page's own successful action took away, before the next read confirms it. */
const hidden = new Set<string>();

function hiddenKey(workspace: string, kind: string, project: string, key: string): string {
	return `${workspace}\u0000${kind}\u0000${project}\u0000${key}`;
}

function notifyHidden(): void {
	for (const listener of [...localStateListeners]) {
		listener();
	}
}

/** Take a line away at once (a question just answered, a to-do just finished); a refusal calls
 * `showWaiting` to put it back with its reason. */
export function hideWaiting(
	kind: string,
	key: string,
	project: string,
	workspace = openWorkspace(),
): void {
	if (localStateListeners.size === 0) {
		return;
	}
	hidden.add(hiddenKey(workspace, kind, project, key));
	notifyHidden();
}

/** Put back a line hidden optimistically: the operation was refused. */
export function showWaiting(
	kind: string,
	key: string,
	project: string,
	workspace = openWorkspace(),
): void {
	hidden.delete(hiddenKey(workspace, kind, project, key));
	notifyHidden();
}

/** A page whose own action just finished asks the bell to read again at once, without waiting
 * for the change notice. */
export function refreshWaitingNow(): void {
	for (const listener of [...localListeners]) {
		listener();
	}
}

/** The lines `orch_waiting` answered for `workspace`. */
export function waitingLinesOf(workspace: string, value: JsonValue): WaitingLine[] {
	const found: WaitingLine[] = [];
	for (const item of asArray(asObject(value).lines)) {
		const one = asObject(item);
		const kind = asText(one.kind);
		const key = asText(one.key);
		if (kind === "" || key === "") {
			continue;
		}
		const ownerKind = asText(one.owner_kind);
		found.push({
			workspace,
			kind,
			key,
			title: asText(one.title),
			project: asText(one.project),
			blocking: one.blocking === true,
			since: typeof one.since === "string" ? one.since : null,
			task: typeof one.task === "string" && one.task !== "" ? one.task : null,
			owner_kind: ownerKind === "" ? null : ownerKind,
		});
	}
	return found;
}

/** Blocking first, then newest. */
export function sortWaiting(lines: readonly WaitingLine[]): WaitingLine[] {
	const when = (one: WaitingLine): number => {
		if (one.since === null) {
			return 0;
		}
		const parsed = Date.parse(one.since);
		return Number.isNaN(parsed) ? 0 : parsed;
	};
	return [...lines].sort(
		(left, right) => Number(right.blocking) - Number(left.blocking) || when(right) - when(left),
	);
}

/** The workspaces `/session/workspaces` names, or null when it cannot be read. */
async function readWorkspaceList(): Promise<string[] | null> {
	try {
		const answer = await globalThis.fetch("/session/workspaces", {
			credentials: "same-origin",
		});
		if (!answer.ok) {
			return null;
		}
		const body: unknown = await answer.json();
		if (
			typeof body === "object" &&
			body !== null &&
			"workspaces" in body &&
			Array.isArray(body.workspaces)
		) {
			return body.workspaces.filter((one): one is string => typeof one === "string");
		}
		return null;
	} catch {
		return null;
	}
}

/** Where a line of the bell goes: its page in its workspace; the click chooses its project
 * (45.12's store of the workspace it goes to). */
export function waitingHref(line: WaitingLine): string {
	const base = (path: string): string => workspaceProjectHref(line.workspace, path, line.project);
	if (line.kind === "question") {
		return base(`/p/orch/questions/${encodeURIComponent(line.key)}`);
	}
	if (line.kind === "merge") {
		const hash = line.task === null ? "" : `#merge-${encodeURIComponent(line.task)}`;
		return `${base("/p/orch/merge")}${hash}`;
	}
	if (line.kind === "action") {
		return `${base("/p/orch/actions")}#${encodeURIComponent(line.key)}`;
	}
	if (line.kind === "permission") {
		return `${base("/p/orch/inbox")}${chatHash(line.key)}`;
	}
	if (line.kind === "answer") {
		const pages: Readonly<Record<string, string>> = {
			task: "tasks",
			feature: "features",
			question: "questions",
			action: "actions",
		};
		const owner = line.owner_kind ?? undefined;
		if (owner === "action") {
			return `${base("/p/orch/actions")}#${encodeURIComponent(line.key)}`;
		}
		const page = owner === undefined ? undefined : pages[owner];
		if (page !== undefined) {
			return base(`/p/orch/${page}/${encodeURIComponent(line.key)}`);
		}
		return base("/p/orch/inbox");
	}
	if (line.task !== null) {
		return base(`/p/orch/tasks/${encodeURIComponent(line.task)}`);
	}
	return base("/p/orch/actions");
}

/**
 * Read what waits in every workspace the person may open: all at first, every 60 s while the
 * tab is visible and when it becomes visible; the open workspace again on its live events.
 * One read at a time for the open workspace and one for all (coalesced), and an answer that
 * was asked for before a newer one never replaces it. When the list of workspaces no longer
 * names one, its lines and failure go with it; when the list cannot be read, the last one
 * known stays.
 *
 * (A merge line says "ready" only as far as udl knows: no pull is fetched here, so a pull the
 * inbox shows under "coming" — its checks still running — may still be listed here.)
 */
export function useWaiting(ctx: UIContext): WaitingState {
	const [state, setState] = useState<WaitingState>(NO_WAITING);
	const [hiddenTick, setHiddenTick] = useState(0);
	useEffect(() => {
		let stopped = false;
		const bump = (): void => {
			setHiddenTick((was) => was + 1);
		};
		localStateListeners.add(bump);
		let known: string[] | null = null;
		const kept = new Map<string, WaitingLine[]>();
		let failed: string[] = [];
		const open = openWorkspace();
		let ticket = 0;
		const applied = new Map<string, number>();

		const read = async (targets: readonly string[]): Promise<void> => {
			const asked = ++ticket;
			const results = await Promise.all(
				targets.map(async (workspace) => {
					const mine = asked;
					try {
						const value = await ctx.callIn(workspace, "orch_waiting", {});
						return {
							workspace,
							lines: waitingLinesOf(workspace, value),
							error: null,
							refused: false,
							ticket: mine,
						};
					} catch (error) {
						return {
							workspace,
							lines: null,
							error: messageOf(error),
							refused: isRefusal(error),
							ticket: mine,
						};
					}
				}),
			);
			if (stopped) {
				return;
			}
			for (const one of results) {
				if (one.ticket < (applied.get(one.workspace) ?? 0)) {
					continue;
				}
				applied.set(one.workspace, one.ticket);
				if (one.lines !== null) {
					kept.set(one.workspace, one.lines);
					failed = failed.filter((name) => name !== one.workspace);
				} else if (one.refused) {
					// (Refused, or no orchestrator there: its lines go, and it is not a failure.)
					kept.delete(one.workspace);
					failed = failed.filter((name) => name !== one.workspace);
				} else if (!failed.includes(one.workspace)) {
					failed = [...failed, one.workspace];
				}
			}
			const lines = sortWaiting([...kept.values()].flat());
			const readNow = new Set(
				results.filter((one) => one.lines !== null).map((one) => one.workspace),
			);
			const present = new Set(
				lines.map((one) => hiddenKey(one.workspace, one.kind, one.project, one.key)),
			);
			for (const one of [...hidden]) {
				const workspace = one.split("\u0000")[0] ?? "";
				if (readNow.has(workspace) && !present.has(one)) {
					hidden.delete(one);
				}
			}
			setState({
				lines,
				failed: [...failed],
				workspaces: known ?? [open],
				loaded: true,
			});
		};

		const readAllNow = async (): Promise<void> => {
			const list = await readWorkspaceList();
			if (stopped) {
				return;
			}
			if (list === null) {
				known = known === null ? [open] : known;
			} else {
				known = list.length === 0 ? [open] : list;
				for (const workspace of [...kept.keys()]) {
					if (!known.includes(workspace)) {
						kept.delete(workspace);
						applied.delete(workspace);
					}
				}
				failed = failed.filter((name) => known?.includes(name));
			}
			await read(known);
		};

		const allReads = coalesced(readAllNow, undefined, true);
		const openReads = coalesced(
			async () => {
				if (known === null) {
					await allReads.ask();
					return;
				}
				if (!known.includes(open)) {
					return;
				}
				await read([open]);
			},
			undefined,
			true,
		);
		const pending = new Set<string>();
		const changeReads = coalesced(
			async () => {
				const targets = [...pending].filter((name) => known === null || known.includes(name));
				pending.clear();
				if (targets.length > 0) {
					await read(targets);
				}
			},
			undefined,
			true,
		);

		void allReads.ask();
		const unsubscribe = ctx.changes(KINDS, (change) => {
			if (change.kind === "*") {
				pending.clear();
				void allReads.ask();
				void openReads.ask();
				return;
			}
			const workspace = change.workspace;
			if (workspace === "*") {
				void allReads.ask();
				return;
			}
			if (workspace === open) {
				void openReads.ask();
				return;
			}
			if (known === null || known.includes(workspace)) {
				pending.add(workspace);
				void changeReads.ask();
			}
		});
		const local = (): void => {
			void allReads.ask();
			void openReads.ask();
		};
		localListeners.add(local);
		const visible = (): void => {
			if (document.visibilityState === "visible") {
				void allReads.ask();
			}
		};
		const timer = setInterval(visible, 600_000);
		document.addEventListener("visibilitychange", visible);
		return () => {
			stopped = true;
			allReads.stop();
			openReads.stop();
			changeReads.stop();
			localListeners.delete(local);
			localStateListeners.delete(bump);
			if (localStateListeners.size === 0) {
				hidden.clear();
			}
			clearInterval(timer);
			document.removeEventListener("visibilitychange", visible);
			unsubscribe();
		};
	}, [ctx]);
	// (One object per change, so whoever follows it with an effect runs once for each.)
	return useMemo(() => {
		void hiddenTick;
		const lines = state.lines.filter(
			(one) => !hidden.has(hiddenKey(one.workspace, one.kind, one.project, one.key)),
		);
		return lines.length === state.lines.length ? state : { ...state, lines };
	}, [state, hiddenTick]);
}
