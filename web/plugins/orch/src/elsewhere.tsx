/**
 * What waits in the person's other projects (45.41), on a page that lists one project: the same
 * lines as the bell's, without the open project's own. It reads nothing: the bell has.
 */

import { useState } from "react";
import { Card } from "./inbox/cards";
import { isNotification, openWorkspace, useWaitingEverywhere, type WaitingState } from "./waiting";
import { Unread, WaitingLines } from "./waitingLines";

/** How many lines the card shows before "Show N more". */
const FIRST = 5;

/** The card's name, which a page's contents list uses too. */
export const ELSEWHERE = "In your other projects";

/** What waits outside `project` of the open workspace, of `kinds` (the bell's own when none is given). */
export function useElsewhere(project: string, kinds?: readonly string[]): WaitingState {
	const waiting = useWaitingEverywhere();
	const here = openWorkspace();
	return {
		...waiting,
		lines: waiting.lines.filter(
			(one) =>
				one.kind !== "permission" &&
				(one.workspace !== here || one.project !== project) &&
				(kinds === undefined ? isNotification(one.kind) : kinds.includes(one.kind)),
		),
	};
}

/** The name of the card of chats that wait for their person. */
export const ASKING = "Chats that ask for permission";

/** The person's chats that ask whether they may use a tool, in every workspace (45.57). */
export function useAsking(): WaitingState {
	const waiting = useWaitingEverywhere();
	return { ...waiting, lines: waiting.lines.filter((one) => one.kind === "permission") };
}

export function Asking({ page }: { readonly page: string }) {
	const { lines, workspaces } = useAsking();
	if (lines.length === 0) {
		return null;
	}
	return (
		<Card count={lines.length} id="asking" page={page} title={ASKING}>
			<WaitingLines lines={lines} workspaces={workspaces} />
		</Card>
	);
}

export function Elsewhere({
	page,
	project,
	kinds,
}: {
	/** The page it is on, which remembers whether it was folded. */
	readonly page: string;
	/** The project the page lists itself. */
	readonly project: string;
	readonly kinds?: readonly string[];
}) {
	const { lines, failed, workspaces } = useElsewhere(project, kinds);
	const [isWhole, setWhole] = useState(false);
	if (lines.length === 0 && failed.length === 0) {
		return null;
	}
	const more = lines.length - FIRST;
	return (
		<Card count={lines.length} id="elsewhere" page={page} title={ELSEWHERE}>
			<WaitingLines lines={isWhole ? lines : lines.slice(0, FIRST)} workspaces={workspaces} />
			<Unread workspaces={failed} />
			{more > 0 && (
				<button
					className="btn btn-ghost btn-sm self-start"
					onClick={() => {
						setWhole(!isWhole);
					}}
					type="button"
				>
					{isWhole ? "Show fewer" : `Show ${more} more`}
				</button>
			)}
		</Card>
	);
}
