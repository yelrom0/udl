import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { isRefusal, messageOf } from "../json";
import { type ProgressReport, progressReportOf } from "../model";
import type { Loaded } from "./inbox";
import { coalesced, on } from "./once";

/** What the progress page holds: the project it shows and its report. */
export interface ProgressState {
	/** The project the numbers are of (the one asked for). */
	readonly project: string;
	/** What it is of: its burn-up, forecast, features, models and recently merged tasks. */
	readonly report: ProgressReport | null;
	readonly loaded: boolean;
	readonly error: string | null;
	readonly refused: boolean;
}

/**
 * What moves what the page draws (28.5): a task changing state, a pull readied or merged, a link
 * refreshed, and an agent's session starting, ending or failing or running out of quota — a
 * merge is what a burn-up counts, and a session's end is when its task's working time is known.
 */
const WATCHED: readonly string[] = [
	"orch.task.changed",
	"orch.task.blocked",
	"orch.task.ready",
	"orch.task.merged",
	"orch.link.changed",
	"orch.session.started",
	"orch.session.ended",
	"orch.session.failed",
	"orch.agent.limited",
];

/**
 * A project's progress (29.11), read from `orch_progress` (27.10).
 *
 * `project` is the one the page chose (the page's rule gives it: the address, the chosen one,
 * the only one, the first by name). `since` is the day the burn-up starts (`YYYY-MM-DD`), and
 * an empty one leaves udl's own thirty days. With no project yet, there is nothing to read.
 */
export function progressStore(
	ctx: UIContext,
	project: string,
	since: string,
	start?: ProgressState,
): Loaded<ProgressState> {
	const store = createStore<ProgressState>(
		() =>
			start ?? {
				project,
				report: null,
				loaded: false,
				error: null,
				refused: false,
			},
	);
	let stopped = false;
	const reads = coalesced(
		async () => {
			// (The day is a date in the URL and an aware datetime to udl: `2026-11-13` is midnight
			// UTC, which is what a request of `since` takes.)
			const asked = since === "" ? { project } : { project, since: `${since}T00:00:00Z` };
			const report = project === "" ? undefined : await ctx.call("orch_progress", asked);
			if (!stopped) {
				store.setState({
					project,
					report: report === undefined ? null : progressReportOf(report),
					loaded: true,
					error: null,
					refused: false,
				});
			}
		},
		(error) => {
			if (!stopped) {
				store.setState((was) =>
					isRefusal(error)
						? {
								project: was.project,
								report: null,
								loaded: true,
								error: messageOf(error),
								refused: true,
							}
						: { loaded: true, error: messageOf(error), refused: was.refused },
				);
			}
		},
	);
	const unsubscribes = on(ctx, WATCHED, () => {
		void reads.ask();
	});
	void reads.ask();
	return {
		store,
		refresh: () => reads.ask(),
		stop: () => {
			stopped = true;
			reads.stop();
			for (const unsubscribe of unsubscribes) {
				unsubscribe();
			}
		},
	};
}
