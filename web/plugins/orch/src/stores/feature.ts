import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { asArray, asNumber, asObject, asText, codeOf, isRefusal, messageOf } from "../json";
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
	readonly code: string | null;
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
	project = "",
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
				code: null,
				refused: false,
			},
	);
	let stopped = false;
	let knownProject = "";
	const reads = coalesced(
		async () => {
			const info = await ctx.call("orch_get_feature", project === "" ? { key } : { key, project });
			// (The project's progress, for its own row: the page does not read the whole project's
			// burn-up — 29.11's page does. It is asked for the feature's project, which is the
			// feature's own answer.)
			const found = asText(asObject(asObject(info).feature).project) || project;
			// (The progress is beside the feature: if udl cannot answer it, the page says so of its
			// own card and draws the rest.)
			const [progress, merge] = await Promise.all([
				orNone(ctx.call("orch_progress", { project: found })),
				// (Q-8: each task with an open pull wears it as a chip.)
				orNone(ctx.call("orch_merge_list", { project: found })),
			]);
			if (!stopped) {
				const feature = featureInfoOf(info);
				knownProject = feature.feature.project;
				store.setState({
					info: feature,
					points: pointsOf(progress, feature.feature.key),
					pace: asNumber(asObject(progress).pace),
					pulls: pullsOf(merge),
					progressAnswered: progress !== undefined,
					error: null,
					code: null,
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
								code: codeOf(error),
								refused: true,
							}
						: { ...was, error: messageOf(error), code: codeOf(error) },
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

/** The pull open on each task, from `orch_merge_list`'s four lists (a merged or done one is not
 * open, so it is not there). */
function pullsOf(merge: JsonValue | undefined): Record<string, OpenPull> {
	const pulls: Record<string, OpenPull> = {};
	const list = asObject(merge);
	for (const row of [...asArray(list.ready), ...asArray(list.coming), ...asArray(list.held)]) {
		const one = asObject(row);
		const task = asText(one.task);
		if (task === "") {
			continue;
		}
		pulls[task] = { number: asNumber(one.number), url: asText(one.url) };
	}
	return pulls;
}

/** One feature's row of `orch_progress`, by its key. */
function pointsOf(progress: JsonValue | undefined, key: string): FeaturePoints {
	for (const value of asArray(asObject(progress).features)) {
		const row = asObject(value);
		if (asText(row.key) !== key) {
			continue;
		}
		return {
			points: asNumber(row.points),
			merged: asNumber(row.merged),
			tasks: typeof row.tasks === "number" ? row.tasks : null,
			tasks_merged: asNumber(row.tasks_merged),
			unsized: asNumber(row.unsized),
			forecast: asText(asObject(row.forecast).likely) || null,
		};
	}
	return NO_POINTS;
}
