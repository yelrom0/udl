/**
 * The notification bell (29.16, 45.17): how many things wait on a person across every
 * workspace they may open — open questions asked of people, To action items due, and pulls
 * Ready to merge — with no badge at zero. Clicking it opens a list, blocking questions first
 * then newest, each line a link to its page in its workspace with its project chosen.
 */

import type { HeaderProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useState } from "react";
import { setQuestionCounts } from "./navCount";
import { chooseProjectIn } from "./stores/project";
import { openWorkspace, useWaiting, type WaitingLine, waitingHref } from "./waiting";
import { workspaceHrefIn } from "./workspace";

/** How many lines the list shows before "and N more". */
const MOST = 30;

/** Under a line: `workspace › project`, or only the project when there is one workspace. */
function where(line: WaitingLine, workspaces: readonly string[]): string {
	if (workspaces.length <= 1) {
		return line.project;
	}
	return line.project === "" ? line.workspace : `${line.workspace} › ${line.project}`;
}

export const Bell: Component<HeaderProps> = ({ ctx }) => {
	const waiting = useWaiting(ctx);
	const [open, setOpen] = useState(false);
	const total = waiting.lines.length;
	const label =
		total === 0
			? "Nothing waits on you"
			: `${total} ${total === 1 ? "thing waits" : "things wait"} on you`;
	const here = openWorkspace();
	useEffect(() => {
		const next = new Map<string, number>();
		for (const one of waiting.lines) {
			if (one.kind === "question" && one.workspace === here) {
				next.set(one.project, (next.get(one.project) ?? 0) + 1);
			}
		}
		setQuestionCounts(ctx, next);
	}, [ctx, waiting.lines, here]);
	const shown = waiting.lines.slice(0, MOST);
	const more = waiting.lines.length - shown.length;
	const inboxWorkspace = shown[0]?.workspace ?? here;
	const inboxProject = shown[0]?.project ?? "";
	return (
		<div className="dropdown dropdown-end">
			<button
				type="button"
				className="btn btn-sm btn-ghost"
				aria-label={label}
				title={label}
				aria-expanded={open}
				onClick={() => setOpen(!open)}
			>
				🔔{total > 0 && <span className="badge badge-sm badge-error">{total}</span>}
			</button>
			{open && (
				<ul className="menu dropdown-content bg-base-200 rounded-box z-30 mt-2 max-h-[70vh] w-80 overflow-y-auto p-2 shadow max-sm:fixed max-sm:inset-x-2 max-sm:top-14 max-sm:mt-0 max-sm:w-auto">
					{waiting.loaded && total === 0 && (
						<li className="px-2 py-1 text-sm opacity-70">Nothing waits on you</li>
					)}
					{shown.map((one) => (
						<li key={`${one.workspace}:${one.kind}:${one.project}:${one.key}`}>
							<a
								href={waitingHref(one)}
								onClick={() => {
									chooseProjectIn(one.workspace, one.project);
								}}
							>
								<span className="flex min-w-0 flex-col">
									<span className="truncate">
										<span className="font-mono">{one.key}</span> {one.title}
									</span>
									<span className="text-xs opacity-60">{where(one, waiting.workspaces)}</span>
								</span>
							</a>
						</li>
					))}
					{waiting.failed.map((name) => (
						<li className="px-2 py-1 text-xs text-error" key={`failed:${name}`}>
							{name} couldn't be read
						</li>
					))}
					{more > 0 && (
						<li>
							<a
								href={`${workspaceHrefIn(inboxWorkspace, "/p/orch/inbox")}${
									inboxProject === "" ? "" : `?project=${encodeURIComponent(inboxProject)}`
								}`}
							>
								and {more} more
							</a>
						</li>
					)}
					<li>
						<a href={workspaceHrefIn(here, "/p/orch/inbox")}>The inbox</a>
					</li>
				</ul>
			)}
		</div>
	);
};
