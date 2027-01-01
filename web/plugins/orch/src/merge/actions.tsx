/**
 * ---------------
 * - actions.tsx -
 * ---------------
 *
 * What only a person can do (29.8): now, after a task merges, and later — each with what came
 * of it when it is finished. The rows are 28.2's, and finishing one calls `orch_finish_action`
 * with the result, which udl writes as a note on the task it is about.
 */

import { TextBox } from "@udl/ui";
import type { UIContext } from "@udl/ui-sdk";
import { useEffect, useRef, useState } from "react";
import { KeyLink } from "../keyLink";
import { Markdown } from "../markdown";
import type { Action } from "../model";
import { Comments, useCommentSource } from "../parts/comments";
import { findInRoot } from "../root";
import { projectQuery } from "../stores/project";
import { hideWaiting, refreshWaitingNow, showWaiting } from "../waiting";
import { workspaceHref } from "../workspace";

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
	others,
	project,
	refresh,
}: {
	readonly action: Action;
	ctx: UIContext;
	readonly failed: boolean;
	readonly finishing: boolean;
	onDone(key: string, result: string): void;
	readonly others: number;
	project: string;
	refresh(): Promise<void>;
}) {
	const [result, setResult] = useState("");
	const commentSource = useCommentSource(ctx, project);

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
					if (result.trim() === "" || finishing) {
						return;
					}
					onDone(action.key, result.trim());
				}}
			>
				<label className="flex min-w-0 flex-1 flex-col gap-1 text-xs">
					Result
					<TextBox
						aria-label={`Result for ${action.key}`}
						className="textarea textarea-bordered w-full"
						onText={setResult}
						rows={2}
						value={result}
					/>
				</label>
				<button className="btn btn-sm" disabled={finishing || result.trim() === ""} type="submit">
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
 * Done. What is finished leaves the list — udl writes the result on the task and moves the
 * action on — so the page asks for the list again rather than dropping the row itself.
 */
export function Actions({ ctx, actions, project, refresh }: ActionsProps) {
	const [finishing, setFinishing] = useState<string | null>(null);
	const [failed, setFailed] = useState<string | null>(null);
	const [said, setSaid] = useState<string | null>(null);
	const [done, setDone] = useState<ReadonlySet<string>>(() => new Set());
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

	const finish = async (key: string, result: string): Promise<void> => {
		setFinishing(key);
		setFailed(null);
		setSaid(null);
		setDone((was) => new Set([...was, key]));
		hideWaiting("action", key, project);
		try {
			await ctx.call("orch_finish_action", { project, key, result });
			refreshWaitingNow();
			await refresh();
		} catch (failure) {
			setDone((was) => {
				const next = new Set(was);
				next.delete(key);
				return next;
			});
			showWaiting("action", key, project);
			setFailed(key);
			setSaid(failure instanceof Error ? failure.message : String(failure));
		} finally {
			setFinishing(null);
		}
	};

	const shownActions = actions.filter((one) => !done.has(one.key));
	return (
		<div className="flex flex-col gap-3" ref={root}>
			{failed !== null && said !== null && said !== "" && (
				<p className="alert alert-error alert-soft text-sm" role="alert">
					{failed}: {said}
				</p>
			)}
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
									finishing={finishing === one.key}
									key={one.key}
									onDone={(key, result) => {
										void finish(key, result);
									}}
									others={
										shownActions.filter(
											(other) =>
												other.key !== one.key && one.task !== null && other.task === one.task,
										).length
									}
									project={project}
									refresh={refresh}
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
