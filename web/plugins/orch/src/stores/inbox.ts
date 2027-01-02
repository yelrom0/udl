import type { UIContext } from "@udl/ui-sdk";
import { createStore, type StoreApi } from "zustand/vanilla";
import { isRefusal, messageOf } from "../json";
import { type Inbox, inboxOf } from "../model";
import { setQuestionCount } from "../navCount";
import { coalesced, onChanges } from "./once";

/** What the inbox store holds: the inbox, or what reading it failed with. */
export interface InboxState {
	readonly inbox: Inbox | null;
	readonly error: string | null;
	readonly refused: boolean;
}

/** A store, and what stops it listening. */
export interface Loaded<T> {
	readonly store: StoreApi<T>;
	/** Read again now: what a page asks after it changed something, to see it without waiting for
	 * the event that says so. */
	refresh(): Promise<void>;
	stop(): void;
}

/**
 * What changes what waits on a person: a pull readied or merged, a link refreshed (which is how
 * a pull's checks and the bot's review reach 28.3's merge list), the auto merge switch, a session
 * starting, ending or failing, an agent out of quota, and — from 28.5 — a question asked or
 * answered, a to-action needed and an agent gone idle. Not `orch.session.event`: that fires for
 * every line a runner streams, and `orch_inbox` reads GitHub.
 */
const KINDS: readonly string[] = [
	"orch_project",
	"orch_feature",
	"orch_task",
	"orch_link",
	"orch_action",
	"orch_question",
	"orch_message",
	"orch_note",
	"orch_agent",
	"orch_agent_session",
	"orch_state_change",
	"orch_wait",
	"orch_review",
	"orch_gate_job",
	"orch_host_issue",
	"orch_model_outage",
	"orch_usage_alert",
];

/** What changes the to-dos alone (an agent without a model is one): nothing about a pull does. */
const TO_DO_KINDS: readonly string[] = [
	"orch_project",
	"orch_task",
	"orch_action",
	"orch_question",
	"orch_note",
	"orch_agent",
	"orch_model_outage",
];

/**
 * The inbox (28.4), read once when the store is made and again when one of the events above
 * moves it: one read at a time, so a burst is one read rather than one per event. With `pulls`
 * false it is read without the merge list, which asks GitHub about each pull (45.56).
 */
export function inboxStore(
	ctx: UIContext,
	who?: "me" | "all",
	project = "",
	start?: InboxState,
	pulls = true,
): Loaded<InboxState> {
	const store = createStore<InboxState>(
		() => start ?? { inbox: null, error: null, refused: false },
	);
	let stopped = false;
	const reads = coalesced(
		async () => {
			const value = await ctx.call("orch_inbox", {
				...(who === undefined ? {} : { who }),
				...(project === "" ? {} : { project }),
				...(pulls ? {} : { pulls }),
			});
			if (!stopped) {
				const inbox = inboxOf(value);
				store.setState({ inbox, error: null, refused: false });
				// (The drawer's question count (29.7's follow-up): what is still being asked. The
				// inbox is the page a person reads first, and it re-reads on 28.5's question
				// events, so the badge moves as questions are asked and answered — and there is
				// none while nothing waits.)
				const open = inbox.questions.filter((one) => one.state === "open").length;
				setQuestionCount(ctx, project !== "" ? project : inbox.project, open);
			}
		},
		(error) => {
			if (!stopped) {
				store.setState((was) =>
					isRefusal(error)
						? { inbox: null, error: messageOf(error), refused: true }
						: { inbox: was.inbox, error: messageOf(error), refused: was.refused },
				);
			}
		},
		true,
	);
	const unsubscribe = onChanges(
		ctx,
		pulls ? KINDS : TO_DO_KINDS,
		() => project || store.getState().inbox?.project || "",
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
