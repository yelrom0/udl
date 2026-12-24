import type { UIContext } from "@udl/ui-sdk";
import { messageOf } from "../json";
import type { Suggestion } from "../model";
import type { State } from "./states";

/** What a drag is carrying: one task's key (and where it is, for a state column), or a suggestion. */
export type What =
	| {
			readonly kind: "task";
			readonly key: string;
			readonly state?: string;
			readonly assignee?: string | null;
	  }
	| { readonly kind: "suggestion"; readonly suggestion: Suggestion };

/** Where it may be put down: an agent's column, a state column, or back in the features pane. */
export type Target =
	| { readonly kind: "agent"; readonly agent: string; readonly position?: number }
	| { readonly kind: "features" }
	| { readonly kind: "state"; readonly state: State };

/** What a drop came to: whether udl refused it, and why (the card says it in place). */
export interface DropResult {
	readonly refused: boolean;
	readonly reason: string | null;
}

const ACCEPTED: DropResult = { refused: false, reason: null };

// (What a drag carries, for as long as it lasts. `dataTransfer` would be the browser's own, but a
// board is one person's page, and this works the same in every browser and in a test.)
let held: What | null = null;

/** What this drag carries (a card's `onDragStart`). */
export function carry(what: What | null): void {
	held = what;
}

/** What the last drag carried. */
export function carrying(): What | null {
	return held;
}

/** The task a drag carries, whichever kind it is. */
export function taskOf(what: What): string {
	return what.kind === "task" ? what.key : what.suggestion.task;
}

/** What a drop asks udl to do, what it says when udl refuses it, and whether it was refused. */
export async function drop(
	ctx: UIContext,
	what: What | null,
	target: Target,
	project: string,
	refresh: () => Promise<void>,
): Promise<DropResult> {
	if (what === null) {
		return ACCEPTED;
	}
	let result: DropResult = ACCEPTED;
	try {
		if (what.kind === "suggestion" && what.suggestion.stack_on !== null) {
			// (Its need is `ready`, not merged: its branch stacks on that one's.)
			const stack = await ctx.confirm(`Stack on #${what.suggestion.stack_on}?`);
			if (!stack) {
				return ACCEPTED;
			}
		}
		const key = taskOf(what);
		if (target.kind === "features") {
			await ctx.call("orch_unassign", { key, project });
		} else if (target.kind === "state") {
			// (A task on an agent's queue dropped on To do leaves its queue: `orch_unassign`, as
			// the features pane does. Every other column asks `orch_move_task`, and udl decides.)
			const onQueue = what.kind === "task" && what.state === "queued" && what.assignee != null;
			if (target.state === "open" && onQueue) {
				await ctx.call("orch_unassign", { key, project });
			} else {
				await ctx.call("orch_move_task", { key, project, to: target.state });
			}
		} else {
			await ctx.call("orch_assign", {
				key,
				agent: target.agent,
				project,
				...(target.position === undefined ? {} : { position: target.position }),
			});
		}
	} catch (failure) {
		// (A drop udl refuses snaps back — the board is read again — and the reason is said.)
		const reason = messageOf(failure);
		ctx.toast(reason, "error");
		result = { refused: true, reason };
	} finally {
		held = null;
		await refresh();
	}
	return result;
}

/** A task put on an agent's queue by the menu or by "Queue it": the drop's own call, with no
 * drag behind it. */
export async function assigned(
	ctx: UIContext,
	key: string,
	agent: string,
	project: string,
	refresh: () => Promise<void>,
): Promise<void> {
	carry({ kind: "task", key });
	await drop(ctx, carrying(), { kind: "agent", agent }, project, refresh);
}

/** An agent's queue set to exactly these keys, in this order. */
export async function reordered(
	ctx: UIContext,
	agent: string,
	keys: readonly string[],
	project: string,
	refresh: () => Promise<void>,
): Promise<void> {
	try {
		await ctx.call("orch_reorder_queue", { agent, keys: [...keys], project });
	} catch (failure) {
		ctx.toast(messageOf(failure), "error");
	} finally {
		held = null;
		await refresh();
	}
}
