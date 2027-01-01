import type { UIContext } from "@udl/ui-sdk";
import { count, decimal, list, number, type Read, shape, text } from "@udl/ui-sdk/read";
import { createStore } from "zustand/vanilla";
import { isRefusal, messageOf } from "../json";
import type { Loaded } from "./inbox";
import { coalesced, onChanges } from "./once";

const ActivityRow = shape({
	kind: text,
	title: text,
	project: text,
	key: text,
	agent: text,
	state: text,
	start: text,
	end: text,
	turns: number,
	tokens: number,
	cost: decimal,
});
/** One row of what a model worked on. */
export type ActivityRow = Read<typeof ActivityRow>;

/** What `orch_model_activity` answers. */
const Activity = shape({ now: list(ActivityRow), recent: list(ActivityRow), total: count });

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
				const { now, recent, total } = Activity.parse(answer);
				store.setState({
					now,
					recent,
					total: total ?? recent.length,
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
