import type { WidgetProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { usePageProject } from "./hooks";
import { openWorkspace, useWaitingEverywhere } from "./waiting";

/**
 * The dashboard's orch widget (29.2): how much waits on a person in this project, so the shell's
 * dashboard says it without opening the plugin's page. It draws what the header's icons have
 * read (45.56): the inbox itself asks GitHub about every pull, for three numbers.
 */
export const Widget: Component<WidgetProps> = ({ ctx }) => {
	const page = usePageProject(ctx, "widget", {}, false);
	const waiting = useWaitingEverywhere();
	const workspace = openWorkspace();
	const unread = waiting.failed.includes(workspace);
	const shownError = page.none
		? null
		: (page.error ?? (unread ? "What waits on a person couldn't be read." : null));
	const loaded = page.loaded && waiting.loaded;
	const count = (kind: string): number =>
		waiting.lines.filter(
			(one) => one.workspace === workspace && one.project === page.project && one.kind === kind,
		).length;
	const questions = count("question");
	return (
		<div className="udl-card card-body gap-2 p-4">
			<h2 className="card-title text-base">Orchestrator</h2>
			{shownError !== null && <p className="text-sm text-error">{shownError}</p>}
			{shownError === null && page.none && (
				<p className="text-sm opacity-70">Nothing waits on a person.</p>
			)}
			{shownError === null && !page.none && !loaded && (
				<p className="text-sm opacity-70">Reading what waits on a person…</p>
			)}
			{shownError === null && !page.none && loaded && (
				<ul className="flex flex-col gap-1 text-sm">
					<li>{`${count("merge")} ready to merge`}</li>
					<li>{questions === 1 ? "1 question" : `${questions} questions`}</li>
					<li>{`${count("action")} to action`}</li>
				</ul>
			)}
		</div>
	);
};
