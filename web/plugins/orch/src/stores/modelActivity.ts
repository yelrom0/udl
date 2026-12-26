import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { asArray, asNumber, asObject, asText, isRefusal, messageOf } from "../json";
import type { Loaded } from "./inbox";
import { coalesced, on, onChanges } from "./once";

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

/** What changes a model's activity: sessions, tasks and chats beginning, ending or changing state,
 * not the lines a runner or chat streams while it answers. */
const WATCHED: readonly string[] = [
	"orch.session.started",
	"orch.session.ended",
	"orch.session.failed",
	"orch.task.changed",
	"orch.chat.started",
	"orch.chat.ended",
	"orch.chat.failed",
	"orch.chat.answered",
	"orch.mention.changed",
];

/** The shortest gap between two reads this page asks for (ms). */
const MIN_GAP_MS = 3_000;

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
	let lastRead = 0;
	let timer: ReturnType<typeof setTimeout> | null = null;
	const ask = (): void => {
		if (stopped) {
			return;
		}
		const wait = Math.max(0, MIN_GAP_MS - (Date.now() - lastRead));
		if (wait === 0) {
			lastRead = Date.now();
			void reads.ask();
			return;
		}
		if (timer === null) {
			timer = setTimeout(() => {
				timer = null;
				if (!stopped) {
					lastRead = Date.now();
					void reads.ask();
				}
			}, wait);
		}
	};
	const unsubscribe = onChanges(ctx, KINDS, () => project, ask);
	const unsubscribes = on(ctx, WATCHED, ask);
	ask();
	return {
		store,
		refresh: () => {
			if (timer !== null) {
				clearTimeout(timer);
				timer = null;
			}
			lastRead = Date.now();
			return reads.ask();
		},
		stop: () => {
			stopped = true;
			if (timer !== null) {
				clearTimeout(timer);
				timer = null;
			}
			reads.stop();
			unsubscribe();
			for (const stop of unsubscribes) {
				stop();
			}
		},
	};
}
