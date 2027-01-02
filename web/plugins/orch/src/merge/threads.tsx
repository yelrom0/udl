/**
 * ---------------
 * - threads.tsx -
 * ---------------
 *
 * The review threads of a pull that are still open (45.61), under its row: what somebody said on
 * a line of its diff, what was answered, and a Close. One that nobody answered is closed with a
 * few words on what became of it, which `orch_close_thread` writes in it first.
 */

import { TextBox } from "@udl/ui";
import type { UIContext } from "@udl/ui-sdk";
import { useState } from "react";
import { Markdown } from "../markdown";
import type { MergeRow, PullThread } from "../model";

/** One open thread: where it is, what was said, and its Close. */
function Thread({
	ctx,
	project,
	refresh,
	row,
	thread,
}: {
	ctx: UIContext;
	project: string;
	refresh(): Promise<void>;
	readonly row: MergeRow;
	readonly thread: PullThread;
}) {
	const [reply, setReply] = useState("");
	const [closing, setClosing] = useState(false);
	const [refused, setRefused] = useState<string | null>(null);
	const where = thread.line === null ? thread.path : `${thread.path}:${thread.line}`;
	const answered = thread.answered_by !== "";

	const close = async (): Promise<void> => {
		setClosing(true);
		setRefused(null);
		try {
			await ctx.call("orch_close_thread", {
				project,
				key: row.task,
				thread: thread.id,
				...(reply.trim() === "" ? {} : { reply: reply.trim() }),
			});
			await refresh();
		} catch (failure) {
			setRefused(failure instanceof Error ? failure.message : String(failure));
		} finally {
			setClosing(false);
		}
	};

	return (
		<li className="flex flex-col gap-1 rounded border border-base-content/10 p-2 text-xs">
			<span className="flex flex-wrap items-baseline gap-2">
				<a className="link break-all font-mono" href={thread.url}>
					{where}
				</a>
				{thread.outdated && <span className="opacity-70">its lines changed since</span>}
				<button
					aria-label={`Close the thread at ${where}`}
					className="btn btn-xs ml-auto"
					disabled={closing || (!answered && reply.trim() === "")}
					onClick={() => {
						void close();
					}}
					type="button"
				>
					{closing ? "Closing…" : "Close"}
				</button>
			</span>
			<span className="font-semibold">{thread.author}</span>
			<Markdown ctx={ctx} project={project} text={thread.text} />
			{answered ? (
				<>
					<span className="font-semibold">{thread.answered_by}</span>
					<Markdown ctx={ctx} project={project} text={thread.answer} />
				</>
			) : (
				<label className="flex flex-col gap-1">
					Nobody answered it yet: what became of it?
					<TextBox
						aria-label={`What became of the thread at ${where}`}
						className="textarea textarea-bordered w-full"
						onText={setReply}
						rows={2}
						value={reply}
					/>
				</label>
			)}
			{refused !== null && (
				<p className="alert alert-error alert-soft text-xs" role="alert">
					{refused}
				</p>
			)}
		</li>
	);
}

/** The open threads of `row`'s pull (nothing where it has none). */
export function Threads({
	ctx,
	project,
	refresh,
	row,
}: {
	ctx: UIContext;
	/** The page's project (a row from the inbox doesn't name its own). */
	project: string;
	/** Read the list again: a closed thread is gone from it. */
	refresh(): Promise<void>;
	readonly row: MergeRow;
}) {
	if (row.threads.length === 0) {
		return null;
	}
	return (
		<ul aria-label={`Open review threads of #${row.number}`} className="flex w-full flex-col gap-2">
			{row.threads.map((thread) => (
				<Thread
					ctx={ctx}
					key={thread.id}
					project={project}
					refresh={refresh}
					row={row}
					thread={thread}
				/>
			))}
		</ul>
	);
}
