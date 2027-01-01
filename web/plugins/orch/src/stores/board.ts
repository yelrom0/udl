import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { shape, text } from "@udl/ui-sdk/read";
import { createStore } from "zustand/vanilla";
import { isRefusal, messageOf } from "../json";
import {
	type Agent,
	type Board,
	boardOf,
	type Feature,
	mergeListOf,
	progressOf,
	type Suggestion,
	type Task,
} from "../model";
import type { Loaded } from "./inbox";
import { coalesced, onChanges } from "./once";

/** The project an answer is of. */
const Named = shape({ project: text });

/** What the board store holds: a project's features, tasks, agents and suggestions. */
export interface BoardState extends Board {
	readonly error: string | null;
	readonly refused: boolean;
	/** Which parts udl refused (not a network failure): a whole-board refusal for features/tasks. */
	readonly refusedParts?: readonly BoardPart[];
	/** A part of the board that failed, by the part's name: it says so in its own place. */
	readonly partErrors: Readonly<Partial<Record<BoardPart, string>>>;
	/** Which parts have arrived: one not yet is a quiet placeholder, not an empty list. */
	readonly arrived: Readonly<Partial<Record<BoardPart, boolean>>>;
}

/** The parts the board draws as they come. */
export type BoardPart = "features" | "tasks" | "agents" | "suggestions" | "merge" | "progress";

/** No part has arrived yet: each draws its quiet placeholder until its answer comes. */
export const NO_PART_ARRIVED: Readonly<Record<BoardPart, boolean>> = {
	features: false,
	tasks: false,
	agents: false,
	suggestions: false,
	merge: false,
	progress: false,
};

/**
 * What moves what the board draws: a pull readied or merged, a link refreshed, and an agent's
 * session starting, ending, failing or running out of quota — which is where its status comes
 * from. `orch.session.event` is a line a runner streamed, not a status change. (28.5's
 * `orch.task.changed` is watched by 29.4's board, where a task's state is drawn.)
 */
const KINDS: readonly string[] = [
	"orch_project",
	"orch_feature",
	"orch_task",
	"orch_link",
	"orch_agent",
	"orch_state_change",
	"orch_wait",
	"orch_review",
	"orch_agent_session",
	"orch_usage_alert",
	"orch_model_outage",
	"orch_gate_job",
];

/** The board's four lists (29.4), read when the store is made and again when any of them moves. */
export function boardStore(ctx: UIContext, wanted = "", start?: BoardState): Loaded<BoardState> {
	const store = createStore<BoardState>(() => {
		const base: BoardState = start ?? {
			project: wanted,
			features: [] as readonly Feature[],
			tasks: [] as readonly Task[],
			agents: [] as readonly Agent[],
			suggestions: [] as readonly Suggestion[],
			merge: mergeListOf(undefined),
			progress: progressOf(undefined),
			error: null,
			refused: false,
			partErrors: {},
			arrived: NO_PART_ARRIVED,
		};
		// (A new store knows the project it was asked for from its first draw, even when its
		// initial state is the shared empty one.)
		return base.project === "" && wanted !== "" ? { ...base, project: wanted } : base;
	});
	let stopped = false;
	// (A whole-board refusal in this read: no part that answers later may bring anything back.)
	let refusedInRead = false;
	const say = (part: BoardPart, error: unknown): void => {
		if (stopped) {
			return;
		}
		const why = messageOf(error);
		const refused = isRefusal(error);
		store.setState((was) => {
			const partErrors = { ...was.partErrors, [part]: why };
			if (refused) {
				const refusedParts = [...new Set([...(was.refusedParts ?? []), part])];
				const whole = part === "features" || part === "tasks";
				if (whole) {
					refusedInRead = true;
					return {
						project: "",
						features: [],
						tasks: [],
						agents: [],
						suggestions: [],
						merge: mergeListOf(undefined),
						progress: progressOf(undefined),
						partErrors,
						error: why,
						arrived: { ...was.arrived, [part]: true },
						refused: true,
						refusedParts,
					};
				}
				const empty: Partial<BoardState> =
					part === "agents"
						? { agents: [] }
						: part === "suggestions"
							? { suggestions: [] }
							: part === "merge"
								? { merge: mergeListOf(undefined) }
								: { progress: progressOf(undefined) };
				return {
					...empty,
					partErrors,
					arrived: { ...was.arrived, [part]: true },
					error: was.error,
					refused: was.refused,
					refusedParts,
				};
			}
			return {
				partErrors,
				arrived: { ...was.arrived, [part]: true },
				error: was.refused ? was.error : (partErrors.features ?? null),
				refused: was.refused,
				refusedParts: was.refusedParts ?? [],
			};
		});
	};
	const got = (part: BoardPart, value: JsonValue): void => {
		if (stopped || refusedInRead) {
			return;
		}
		store.setState((was) => {
			const partErrors = { ...was.partErrors };
			delete partErrors[part];
			const arrived = { ...was.arrived, [part]: true };
			const error = partErrors.features ?? null;
			const refusedParts = (was.refusedParts ?? []).filter((one) => one !== part);
			const refused = refusedParts.some((one) => one === "features" || one === "tasks");
			const keep = { refused, refusedParts };
			switch (part) {
				case "features": {
					const parsed = boardOf(value, undefined, undefined, undefined);
					return {
						project: wanted === "" ? parsed.project : wanted,
						features: parsed.features,
						partErrors,
						arrived,
						error,
						...keep,
					};
				}
				case "tasks":
					return {
						tasks: boardOf(undefined, value, undefined, undefined).tasks,
						partErrors,
						arrived,
						error,
						...keep,
					};
				case "agents":
					return {
						agents: boardOf(undefined, undefined, value, undefined).agents,
						partErrors,
						arrived,
						error,
						...keep,
					};
				case "suggestions":
					return {
						suggestions: boardOf(undefined, undefined, undefined, value).suggestions,
						partErrors,
						arrived,
						error,
						...keep,
					};
				case "merge":
					return { merge: mergeListOf(value), partErrors, arrived, error, ...keep };
				case "progress":
					return { progress: progressOf(value), partErrors, arrived, error, ...keep };
			}
		});
	};
	const part = (name: BoardPart, call: Promise<JsonValue>): Promise<void> =>
		call.then(
			(value) => {
				got(name, value);
			},
			(error: unknown) => {
				say(name, error);
			},
		);
	const reads = coalesced(
		async () => {
			refusedInRead = false;
			store.setState((was) =>
				was.refused
					? {
							...was,
							error: null,
							refused: false,
							refusedParts: [],
							partErrors: {},
							arrived: NO_PART_ARRIVED,
						}
					: was,
			);
			// (With the project known, everything is asked together. Without it, the features name
			// the project first: every other read is asked for that project.)
			if (wanted !== "") {
				await Promise.all([
					part("features", ctx.call("orch_list_features", { project: wanted, brief: true })),
					part("tasks", ctx.call("orch_list_tasks", { project: wanted, brief: true })),
					part("agents", ctx.call("orch_list_agents", { project: wanted })),
					part("suggestions", ctx.call("orch_suggest", { project: wanted })),
					part("merge", ctx.call("orch_merge_list", { project: wanted })),
					part("progress", ctx.call("orch_progress", { project: wanted })),
				]);
				return;
			}
			let features: JsonValue;
			try {
				features = await ctx.call("orch_list_features", { brief: true });
			} catch (error) {
				say("features", error);
				return;
			}
			got("features", features);
			const project = Named.parse(features).project;
			await Promise.all([
				part("tasks", ctx.call("orch_list_tasks", { project, brief: true })),
				part("agents", ctx.call("orch_list_agents", { project })),
				part("suggestions", ctx.call("orch_suggest", { project })),
				part("merge", ctx.call("orch_merge_list", { project })),
				part("progress", ctx.call("orch_progress", { project })),
			]);
		},
		undefined,
		true,
	);
	const unsubscribe = onChanges(
		ctx,
		KINDS,
		() => wanted || store.getState().project,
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
