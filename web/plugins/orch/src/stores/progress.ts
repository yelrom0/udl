import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { isRefusal, messageOf } from "../json";
import { type ProgressReport, progressReportOf } from "../model";
import type { Loaded } from "./inbox";
import { coalesced, onChanges } from "./once";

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
const KINDS: readonly string[] = [
	"orch_project",
	"orch_feature",
	"orch_task",
	"orch_link",
	"orch_agent",
	"orch_agent_session",
	"orch_usage_alert",
	"orch_model_outage",
	"orch_review",
	"orch_gate_job",
	"orch_state_change",
	"orch_wait",
];

/** The days a named range starts before today (`all` asks udl for the earliest day). */
const RANGE_DAYS: Readonly<Record<string, number>> = { "2w": 14, "6w": 42 };

/**
 * A project's progress (29.11, 45.5), read from `orch_progress` (27.10).
 *
 * `project` is the one the page chose (the page's rule gives it: the address, the chosen one,
 * the only one, the first by name). `range` is `2w`, `6w` or `all`: the first two ask for a
 * `since` day that many days back, and `all` asks udl to start at the earliest task day. With no
 * project yet, there is nothing to read.
 */
export function progressStore(
	ctx: UIContext,
	project: string,
	range: string,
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
			const asked: Record<string, string | boolean> = { project };
			if (range === "all") {
				asked.all = true;
			} else {
				const days = RANGE_DAYS[range] ?? 42;
				const since = new Date(Date.now() - days * 86_400_000).toISOString().slice(0, 10);
				asked.since = `${since}T00:00:00Z`;
			}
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
		true,
	);
	const unsubscribe = onChanges(
		ctx,
		KINDS,
		() => project,
		() => {
			void reads.ask();
		},
	);
	void reads.ask();
	return {
		store,
		refresh: () => reads.ask(),
		stop: () => {
			stopped = true;
			reads.stop();
			unsubscribe();
		},
	};
}
