import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { asArray, asNumber, asObject, asText, isRefusal, messageOf } from "../json";
import type { Loaded } from "./inbox";
import { coalesced, onChanges } from "./once";

/** One row of what a model worked on. */
export interface ActivityRow {
	readonly kind: string;
	readonly title: string;
	readonly project: string;
	readonly key: string;
	readonly agent: string;
	readonly state: string;
	readonly start: string;
	readonly end: string;
	readonly turns: number;
	readonly tokens: number;
	readonly cost: number | null;
}

/** What a model's page holds: what runs on it now, what it worked on lately, and the total. */
export interface ModelActivityState {
	readonly now: readonly ActivityRow[];
	readonly recent: readonly ActivityRow[];
	readonly total: number;
	readonly loaded: boolean;
	readonly error: string | null;
	readonly refused: boolean;
}

/** What changes a model's activity: sessions, tasks and chats moving. */
const KINDS: readonly string[] = [
	"orch_agent_session",
	"orch_task",
	"orch_agent",
	"orch_link",
	"orch_action",
	"orch_question",
];

/** The rows of an answer's `now` or `recent` list. */
export function rowsOf(value: JsonValue | undefined): ActivityRow[] {
	return asArray(value).map((one) => {
		const row = asObject(one);
		const cost = row.cost;
		return {
			kind: asText(row.kind),
			title: asText(row.title),
			project: asText(row.project),
			key: asText(row.key),
			agent: asText(row.agent),
			state: asText(row.state),
			start: asText(row.start),
			end: asText(row.end),
			turns: asNumber(row.turns),
			tokens: asNumber(row.tokens),
			cost: typeof cost === "number" ? cost : typeof cost === "string" ? Number(cost) : null,
		};
	});
}

/** The empty state of a model's page before its first read. */
export const NO_MODEL_ACTIVITY: ModelActivityState = {
	now: [],
	recent: [],
	total: 0,
	loaded: false,
	error: null,
	refused: false,
};

/**
 * A model's page (20.12): its `now` and `recent` rows, read once when opened and again after
 * the events that can change them (coalesced, so a burst is one read).
 */
export function modelActivityStore(
	ctx: UIContext,
	provider: string,
	name: string,
	kind: string,
	project: string,
	offset: number,
	start?: ModelActivityState,
): Loaded<ModelActivityState> {
	const store = createStore<ModelActivityState>(() => start ?? NO_MODEL_ACTIVITY);
	let stopped = false;
	const reads = coalesced(
		async () => {
			const request: Record<string, string | number> = {
				model: name,
				limit: 50,
				offset,
			};
			if (provider !== "") {
				request.provider = provider;
			}
			if (kind !== "") {
				request.kind = kind;
			}
			if (project !== "") {
				request.project = project;
			}
			const answer = await ctx.call("orch_model_activity", request);
			if (!stopped) {
				const said = asObject(answer);
				const recent = rowsOf(said.recent);
				store.setState({
					now: rowsOf(said.now),
					recent,
					total: asNumber(said.total, recent.length),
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
								now: [],
								recent: [],
								total: 0,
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
