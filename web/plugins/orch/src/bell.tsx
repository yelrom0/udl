/**
 * The notification bell (29.16, 45.17) and the questions icon beside it (45.28): how many
 * things wait on a person across every workspace they may open — open questions asked of
 * people, To action items due, and pulls Ready to merge — with no badge at zero. The bell
 * counts everything; the questions icon counts only the open questions and opens a pop-out of
 * questions. One pop-out component draws both, so long-text fixes hold for both.
 */

import type { HeaderProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect } from "react";
import { HeaderPopout } from "./HeaderPopout";
import { setQuestionCounts } from "./navCount";
import { chooseProjectIn, selectedProject } from "./stores/project";
import { openWorkspace, useWaiting, type WaitingLine, waitingHref } from "./waiting";
import { workspaceHrefIn } from "./workspace";

/** How many lines a pop-out shows before "and N more". */
const MOST = 30;

/** The bell's outline icon (lucide's `bell`), drawn as the shell's `Icon` draws its own. */
function BellIcon() {
	return (
		<svg
			aria-hidden="true"
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			strokeWidth={2}
			strokeLinecap="round"
			strokeLinejoin="round"
			className="size-4"
		>
			<path d="M10.268 21a2 2 0 0 0 3.464 0" />
			<path d="M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326" />
		</svg>
	);
}

/** The questions icon (lucide's `message-circle-question-mark`). */
function QuestionsIcon() {
	return (
		<svg
			aria-hidden="true"
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			strokeWidth={2}
			strokeLinecap="round"
			strokeLinejoin="round"
			className="size-4"
		>
			<path d="M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719" />
			<path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
			<path d="M12 17h.01" />
		</svg>
	);
}

/** Under a line: `workspace › project`, or only the project when there is one workspace. */
function where(line: WaitingLine, workspaces: readonly string[]): string {
	if (workspaces.length <= 1) {
		return line.project;
	}
	return line.project === "" ? line.workspace : `${line.workspace} › ${line.project}`;
}

/** The lines of a pop-out: every line stays inside it, a title takes two lines at most and
 * breaks an unbroken word, and the place below is cut to one line. */
function Lines({
	lines,
	workspaces,
}: {
	readonly lines: readonly WaitingLine[];
	readonly workspaces: readonly string[];
}) {
	return (
		<ul className="flex w-full min-w-0 flex-col">
			{lines.map((one) => {
				const place = where(one, workspaces);
				return (
					<li key={`${one.workspace}:${one.kind}:${one.project}:${one.key}`} className="min-w-0">
						<a
							href={waitingHref(one)}
							onClick={() => {
								chooseProjectIn(one.workspace, one.project);
							}}
							className="flex min-w-0 max-w-full flex-col gap-0.5 rounded-lg px-2 py-1.5 hover:bg-base-300"
						>
							<span
								className="line-clamp-2 min-w-0 max-w-full text-sm [overflow-wrap:anywhere]"
								title={one.title}
							>
								{one.kind !== "answer" && <span className="font-mono">{one.key}</span>}{" "}
								{one.title}
							</span>
							<span className="block min-w-0 max-w-full truncate text-xs opacity-60" title={place}>
								{place}
							</span>
						</a>
					</li>
				);
			})}
		</ul>
	);
}

function Failed({ failed }: { readonly failed: readonly string[] }) {
	if (failed.length === 0) {
		return null;
	}
	return (
		<ul className="flex w-full min-w-0 flex-col">
			{failed.map((name) => (
				<li
					className="max-w-full px-2 py-1 text-xs text-error [overflow-wrap:anywhere]"
					key={`failed:${name}`}
				>
					{name} couldn't be read
				</li>
			))}
		</ul>
	);
}

export const Bell: Component<HeaderProps> = ({ ctx }) => {
	const waiting = useWaiting(ctx);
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

	const questions = waiting.lines.filter((one) => one.kind === "question");
	const questionLabel =
		questions.length === 0
			? "No questions wait for an answer"
			: `${questions.length} ${
					questions.length === 1 ? "question waits" : "questions wait"
				} for an answer`;
	const shownQuestions = questions.slice(0, MOST);
	const moreQuestions = questions.length - shownQuestions.length;
	const chosen = selectedProject();
	const allQuestions = `${workspaceHrefIn(here, "/p/orch/questions")}${
		chosen === "" ? "" : `?project=${encodeURIComponent(chosen)}`
	}`;

	return (
		<div className="flex items-center">
			<HeaderPopout
				id="bell"
				label={label}
				panelLabel="What waits on you"
				badge={total}
				icon={<BellIcon />}
			>
				{waiting.loaded && total === 0 && (
					<p className="px-2 py-1 text-sm opacity-70">Nothing waits on you</p>
				)}
				<Lines lines={shown} workspaces={waiting.workspaces} />
				<Failed failed={waiting.failed} />
				{more > 0 && (
					<ul className="flex w-full min-w-0 flex-col">
						<li className="min-w-0">
							<a
								href={`${workspaceHrefIn(inboxWorkspace, "/p/orch/inbox")}${
									inboxProject === "" ? "" : `?project=${encodeURIComponent(inboxProject)}`
								}`}
								className="block px-2 py-1 text-sm hover:bg-base-300"
							>
								and {more} more
							</a>
						</li>
					</ul>
				)}
				<ul className="flex w-full min-w-0 flex-col">
					<li className="min-w-0">
						<a
							href={workspaceHrefIn(here, "/p/orch/inbox")}
							className="block px-2 py-1 text-sm hover:bg-base-300"
						>
							The inbox
						</a>
					</li>
				</ul>
			</HeaderPopout>
			<HeaderPopout
				id="questions"
				label={questionLabel}
				panelLabel="Questions"
				badge={questions.length}
				icon={<QuestionsIcon />}
			>
				{waiting.loaded && questions.length === 0 && (
					<p className="px-2 py-1 text-sm opacity-70">No questions wait for an answer</p>
				)}
				<Lines lines={shownQuestions} workspaces={waiting.workspaces} />
				<Failed failed={waiting.failed} />
				{moreQuestions > 0 && (
					<ul className="flex w-full min-w-0 flex-col">
						<li className="min-w-0">
							<a href={allQuestions} className="block px-2 py-1 text-sm hover:bg-base-300">
								and {moreQuestions} more
							</a>
						</li>
					</ul>
				)}
				<ul className="flex w-full min-w-0 flex-col">
					<li className="min-w-0">
						<a href={allQuestions} className="block px-2 py-1 text-sm hover:bg-base-300">
							All questions
						</a>
					</li>
				</ul>
			</HeaderPopout>
		</div>
	);
};
