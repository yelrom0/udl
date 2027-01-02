/**
 * ---------------
 * - actions.tsx -
 * ---------------
 *
 * What only a person can do (29.8): now, after a task merges, and later — each with what came
 * of it when it is finished. The rows are 28.2's, and finishing one calls `orch_finish_action`
 * with the result, which udl writes as a note on the task it is about. A finished one says so
 * where it stood, with Undo (45.45).
 */

import { TextBox, type TextBoxHandle } from "@udl/ui";
import type { UIContext } from "@udl/ui-sdk";
import { useEffect, useId, useRef, useState } from "react";
import { forWhom } from "../forWhom";
import { KeyLink } from "../keyLink";
import { withKey, withoutKey } from "../keys";
import { Markdown } from "../markdown";
import type { Action } from "../model";
import { Comments, useCommentSource } from "../parts/comments";
import { findInRoot } from "../root";
import { inPlace, keysAbove, type Settled, SettledRow, SettledSaid, useSettled } from "../settled";
import { projectQuery } from "../stores/project";
import { hideWaiting, refreshWaitingNow, showWaiting } from "../waiting";
import { workspaceHref } from "../workspace";

/** A to-do's key, as the settled rows go by it. */
const keyOf = (one: Action): string => one.key;

/** What the page is given: the actions, the project, and what it does with a finish. */
export interface ActionsProps {
	ctx: UIContext;
	readonly actions: readonly Action[];
	project: string;
	/** Read it again: what the page asks after a finish, to see the list without a reload. */
	refresh(): Promise<void>;
}

/** One thing only a person can do, with a result box and its Done (29.8). */
function Row({
	action,
	ctx,
	failed,
	finishing,
	onDone,
	onGone,
	onUndo,
	others,
	project,
	refresh,
	settled,
	undoing,
}: {
	readonly action: Action;
	ctx: UIContext;
	readonly failed: boolean;
	readonly finishing: boolean;
	onDone(action: Action, result: string, byKeyboard: boolean): void;
	onGone(key: string): void;
	onUndo(key: string): void;
	readonly others: number;
	project: string;
	refresh(): Promise<void>;
	/** That it was finished on this page a moment ago. */
	readonly settled: Settled<Action> | undefined;
	readonly undoing: boolean;
}) {
	const [result, setResult] = useState("");
	/** Whether Done was pressed with nothing written (45.68). */
	const [asked, setAsked] = useState(false);
	const askedId = useId();
	const box = useRef<TextBoxHandle>(null);
	const byKeyboard = useRef(false);
	const commentSource = useCommentSource(ctx, project);

	if (settled !== undefined) {
		return (
			<SettledRow
				busy={undoing}
				byKeyboard={settled.byKeyboard}
				id={action.key}
				onGone={() => {
					onGone(action.key);
				}}
				onUndo={() => {
					onUndo(action.key);
				}}
				said={settled.said}
			>
				<span className="badge badge-ghost badge-sm">{action.key}</span>
				<span className="min-w-0 flex-1 basis-40">{action.title}</span>
			</SettledRow>
		);
	}
	return (
		<li
			aria-invalid={failed || undefined}
			className="flex flex-col gap-2 border-base-content/10 border-b py-2 text-sm last:border-b-0"
			id={action.key}
		>
			<span className="flex flex-wrap items-baseline gap-2">
				<span className="badge badge-ghost badge-sm">{action.key}</span>
				{action.agent === null ? (
					<span className="min-w-0 flex-1">{action.title}</span>
				) : (
					<a
						className="link link-hover min-w-0 flex-1"
						href={workspaceHref(`/ui/p/orch/agents/${encodeURIComponent(action.agent)}`)}
					>
						{action.title}
					</a>
				)}
				<span className="text-xs opacity-70">{forWhom(action.assignee, action)}</span>
				{action.after !== null && (
					<span className="text-xs opacity-70">
						after <KeyLink kind="task" label={action.after} project={project} />
					</span>
				)}
			</span>
			{action.text !== "" && <Markdown ctx={ctx} project={project} text={action.text} />}
			{action.task !== null && (
				<span className="flex flex-wrap items-baseline gap-2 text-xs">
					<a
						className="link"
						href={`${workspaceHref(`/ui/p/orch/tasks/${action.task}`)}${projectQuery(project)}`}
					>
						{action.task}
					</a>
					{others > 0 && <span className="opacity-70">{`${others} more for ${action.task}`}</span>}
				</span>
			)}
			<form
				className="flex flex-wrap items-end gap-2"
				onSubmit={(event) => {
					event.preventDefault();
					if (finishing) {
						return;
					}
					if (result.trim() === "") {
						setAsked(true);
						box.current?.focus();
						return;
					}
					onDone(action, result.trim(), byKeyboard.current);
				}}
			>
				<label className="flex min-w-0 flex-1 flex-col gap-1 text-xs">
					Result
					<TextBox
						aria-describedby={asked ? askedId : undefined}
						aria-invalid={asked || undefined}
						aria-label={`Result for ${action.key}`}
						className="textarea textarea-bordered w-full"
						onText={(text) => {
							setResult(text);
							setAsked(false);
						}}
						ref={box}
						rows={2}
						value={result}
					/>
					{asked && (
						<span className="text-error" id={askedId}>
							Write what came of it first.
						</span>
					)}
				</label>
				<button
					className="btn btn-sm"
					disabled={finishing}
					onClick={(event) => {
						// (A click that no pointer made is the keyboard's.)
						byKeyboard.current = event.detail === 0;
					}}
					type="submit"
				>
					{finishing ? "Finishing…" : "Done"}
				</button>
			</form>
			<Comments
				ctx={ctx}
				item={`action:${project}:${action.key}`}
				project={project}
				spec={action.text}
				notes={action.notes}
				onAdd={async (note) => {
					await ctx.call("orch_add_note", {
						owner_kind: "action",
						owner: action.key,
						project,
						...note,
					});
					await refresh();
				}}
				onRetryMention={async (run) => {
					await ctx.call("orch_retry_mention", { run });
					await refresh();
				}}
				onStopMention={async (run) => {
					await ctx.call("orch_stop_mention", { run });
					await refresh();
				}}
				page="actions"
				source={commentSource}
			/>
		</li>
	);
}

/**
 * Now, then after, then later (29.8): each thing a person can do, with a result box and its
 * Done. What is finished leaves the list (udl writes the result on the task and moves the action
 * on), and the page keeps it where it stood for a while, with Undo (45.45).
 */
export function Actions({ ctx, actions, project, refresh }: ActionsProps) {
	const [finishing, setFinishing] = useState<ReadonlySet<string>>(() => new Set());
	const [undoing, setUndoing] = useState<ReadonlySet<string>>(() => new Set());
	const [told, setTold] = useState("");
	const settling = useSettled<Action>(project);
	const [failed, setFailed] = useState<string | null>(null);
	const [said, setSaid] = useState<string | null>(null);
	// (What comes back after the page moved on to another project is not said there.)
	const liveProject = useRef(project);
	liveProject.current = project;
	const moved = (): boolean => liveProject.current !== project;
	useEffect(() => {
		void project;
		setFinishing(new Set());
		setUndoing(new Set());
		setTold("");
		setFailed(null);
		setSaid(null);
	}, [project]);
	// (Coming in at `#A-1`, from the inbox or the bell: the to-do is scrolled into view, also
	// when the list only arrives after the page opened — once per address, so a later read of
	// the list does not pull the page back while somebody reads or types elsewhere.)
	const scrolled = useRef<string | null>(null);
	const root = useRef<HTMLDivElement>(null);
	useEffect(() => {
		const follow = (): void => {
			const hash = window.location.hash;
			if (actions.length === 0 || !hash.startsWith("#") || scrolled.current === hash) {
				return;
			}
			let id: string;
			try {
				id = decodeURIComponent(hash.slice(1));
			} catch {
				return;
			}
			if (!actions.some((one) => one.key === id)) {
				return;
			}
			const found = findInRoot(root.current, id);
			if (found === null) {
				return;
			}
			scrolled.current = hash;
			found.scrollIntoView({ block: "center" });
		};
		follow();
		window.addEventListener("hashchange", follow);
		return () => {
			window.removeEventListener("hashchange", follow);
		};
	}, [actions]);

	const shownActions = inPlace(actions, settling.rows, keyOf);

	/** A refusal: which to-do it is about, and why. */
	const refuse = (key: string, failure: unknown): void => {
		setFailed(key);
		setSaid(failure instanceof Error ? failure.message : String(failure));
	};

	const finish = async (action: Action, result: string, byKeyboard: boolean): Promise<void> => {
		const { key } = action;
		const above = keysAbove(shownActions, key, keyOf);
		setFinishing((was) => withKey(was, key));
		setFailed(null);
		setSaid(null);
		hideWaiting("action", key, project);
		try {
			await ctx.call("orch_finish_action", { project, key, result });
			refreshWaitingNow();
			if (moved()) {
				return;
			}
			settling.add(key, { item: action, said: "Finished", above, byKeyboard });
			setTold(`${key} is done. Undo is available.`);
			await refresh();
		} catch (failure) {
			showWaiting("action", key, project);
			if (!moved()) {
				refuse(key, failure);
			}
		} finally {
			if (!moved()) {
				setFinishing((was) => withoutKey(was, key));
			}
		}
	};

	const undo = async (key: string): Promise<void> => {
		setUndoing((was) => withKey(was, key));
		setFailed(null);
		setSaid(null);
		try {
			await ctx.call("orch_undo_action", { project, key });
			showWaiting("action", key, project);
			refreshWaitingNow();
			// (Read before the row goes back: until then the list doesn't have it, and the to-do
			// would be gone for a moment.)
			await refresh();
			if (!moved()) {
				settling.drop(key);
				setTold(`${key} is open again.`);
			}
		} catch (failure) {
			if (!moved()) {
				refuse(key, failure);
			}
		} finally {
			if (!moved()) {
				setUndoing((was) => withoutKey(was, key));
			}
		}
	};

	return (
		<div className="flex flex-col gap-3" ref={root}>
			{failed !== null && said !== null && said !== "" && (
				<p className="alert alert-error alert-soft text-sm" role="alert">
					{failed}: {said}
				</p>
			)}
			<SettledSaid text={told} />
			{shownActions.length === 0 && <p className="text-sm opacity-70">Nothing needs a person.</p>}
			{GROUPS.map((group) => {
				const mine = shownActions.filter((one) => one.when === group.when);
				if (mine.length === 0) {
					return null;
				}
				return (
					<section className="flex flex-col gap-1" key={group.when}>
						<h2 className="text-xs font-semibold uppercase tracking-wide opacity-60">
							{group.title}
						</h2>
						<ul className="flex flex-col">
							{mine.map((one) => (
								<Row
									action={one}
									ctx={ctx}
									failed={failed === one.key}
									finishing={finishing.has(one.key)}
									key={one.key}
									onDone={(action, result, byKeyboard) => {
										void finish(action, result, byKeyboard);
									}}
									onGone={settling.drop}
									onUndo={(key) => {
										void undo(key);
									}}
									others={
										shownActions.filter(
											(other) =>
												other.key !== one.key &&
												one.task !== null &&
												other.task === one.task &&
												!settling.rows.has(other.key),
										).length
									}
									project={project}
									refresh={refresh}
									settled={settling.rows.get(one.key)}
									undoing={undoing.has(one.key)}
								/>
							))}
						</ul>
					</section>
				);
			})}
		</div>
	);
}

/** The three groups an action can be in (28.2), in the order a person reads them. */
const GROUPS: readonly { readonly when: string; readonly title: string }[] = [
	{ when: "now", title: "Now" },
	{ when: "after", title: "After" },
	{ when: "later", title: "Later" },
];
