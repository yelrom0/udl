import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { count, filled, list, number, type Read, shape, text } from "@udl/ui-sdk/read";
import { createStore } from "zustand/vanilla";
import { isRefusal, messageOf } from "../json";
import { type FeatureInfo, featureInfoOf } from "../model";
import type { Loaded } from "./inbox";
import { coalesced, onChanges, orNone } from "./once";

/** A feature's own share of the project's progress (27.10, per Q-8; 45.19's task counts). */
export interface FeaturePoints {
	readonly points: number;
	readonly merged: number;
	/** How many tasks it has (null: an older udl sent no task counts). */
	readonly tasks: number | null;
	readonly tasks_merged: number;
	readonly unsized: number;
	readonly forecast: string | null;
}

/** A feature's progress before it is read (and when it could not be). */
const NO_POINTS: FeaturePoints = {
	points: 0,
	merged: 0,
	tasks: null,
	tasks_merged: 0,
	unsized: 0,
	forecast: null,
};

/** A pull that is open on a task (Q-8: the chip on a feature's task row). */
export interface OpenPull {
	readonly number: number;
	readonly url: string;
}

/** What a feature's page holds: the feature, its progress row, the project's pace, and the
 * pulls open on its tasks. */
export interface FeatureState {
	readonly info: FeatureInfo | null;
	readonly points: FeaturePoints;
	readonly pace: number;
	/** The pull open on each task, by its key. */
	readonly pulls: Readonly<Record<string, OpenPull>>;
	/** Whether `orch_progress` answered (its forecast is known, even when it gave none). */
	readonly progressAnswered: boolean;
	readonly error: string | null;
	readonly refused: boolean;
}

/**
 * What changes a feature's page: a task of it moving (its totals, its list), a pull readied or
 * merged (its links and its points), a link refreshed, and a note or a spec written.
 */
const KINDS: readonly string[] = [
	"orch_project",
	"orch_feature",
	"orch_task",
	"orch_link",
	"orch_question",
	"orch_message",
	"orch_note",
	"orch_action",
	"orch_agent",
	"orch_agent_session",
	"orch_usage_alert",
	"orch_model_outage",
	"orch_review",
	"orch_gate_job",
	"orch_state_change",
	"orch_wait",
];

/** A feature's page (29.5), read when the store is made and again when any of the above moves. */
export function featureStore(
	ctx: UIContext,
	key: string,
	start?: FeatureState,
): Loaded<FeatureState> {
	const store = createStore<FeatureState>(
		() =>
			start ?? {
				info: null,
				points: NO_POINTS,
				pace: 0,
				pulls: {},
				progressAnswered: false,
				error: null,
				refused: false,
			},
	);
	let stopped = false;
	let knownProject = "";
	const reads = coalesced(
		async () => {
			const info = await ctx.call("orch_get_feature", { key });
			// (The project's progress, for its own row: the page does not read the whole project's
			// burn-up — 29.11's page does. It is asked for the feature's project, which is the
			// feature's own answer.)
			const project = FeatureAnswer.parse(info).feature.project;
			// (The progress is beside the feature: if udl cannot answer it, the page says so of its
			// own card and draws the rest.)
			const [progress, merge] = await Promise.all([
				orNone(ctx.call("orch_progress", { project })),
				// (Q-8: each task with an open pull wears it as a chip.)
				orNone(ctx.call("orch_merge_list", { project })),
			]);
			if (!stopped) {
				const feature = featureInfoOf(info);
				const said = ProgressAnswer.parse(progress);
				knownProject = feature.feature.project;
				store.setState({
					info: feature,
					points: pointsOf(said, feature.feature.key),
					pace: said.pace,
					pulls: pullsOf(merge),
					progressAnswered: progress !== undefined,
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
								info: null,
								points: NO_POINTS,
								pace: 0,
								pulls: {},
								progressAnswered: false,
								error: messageOf(error),
								refused: true,
							}
						: { ...was, error: messageOf(error) },
				);
			}
		},
		true,
	);
	const unsubscribe = onChanges(
		ctx,
		KINDS,
		() => knownProject,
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

/** The feature's own answer, as far as asking for the rest needs it. */
const FeatureAnswer = shape({ feature: shape({ project: text }) });

/** `orch_merge_list`'s rows, as far as a task's chip needs them. */
const Pulls = list(shape({ task: text, number, url: text }));
const MergeAnswer = shape({ ready: Pulls, coming: Pulls, held: Pulls });

/** The pull open on each task, from `orch_merge_list`'s four lists (a merged or done one is not
 * open, so it is not there). */
function pullsOf(merge: JsonValue | undefined): Record<string, OpenPull> {
	const pulls: Record<string, OpenPull> = {};
	const { ready, coming, held } = MergeAnswer.parse(merge);
	for (const { task, ...pull } of [...ready, ...coming, ...held]) {
		if (task !== "") {
			pulls[task] = pull;
		}
	}
	return pulls;
}

/** What `orch_progress` says of the project, and of each of its features. */
const ProgressAnswer = shape({
	pace: number,
	features: list(
		shape({
			key: text,
			points: number,
			merged: number,
			tasks: count,
			tasks_merged: number,
			unsized: number,
			forecast: shape({ likely: filled }),
		}),
	),
});

/** One feature's row of `orch_progress`, by its key. */
function pointsOf(progress: Read<typeof ProgressAnswer>, key: string): FeaturePoints {
	const row = progress.features.find((one) => one.key === key);
	if (row === undefined) {
		return NO_POINTS;
	}
	const { key: _key, forecast, ...points } = row;
	return { ...points, forecast: forecast.likely };
}
