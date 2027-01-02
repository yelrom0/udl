/**
 * What a chat can be started with (45.66): what udl offers, and the last ones this browser used.
 * The side panel's chat and the comment box's share both, so a model chosen in one is first in
 * the other.
 */

import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { messageOf } from "../json";
import { type ChatModelGroup, chatModelsOf } from "../model";
import { list, shape, text } from "../read";
import { scopedKey } from "../workspace";
import type { Loaded } from "./inbox";

/** What a person chose: a program on a machine, or a model through a connection. */
export interface ChatPick {
	/** The program (empty for a model of an AI service). */
	readonly runner: string;
	readonly host: string;
	/** The connection it goes through (empty for a program). */
	readonly provider: string;
	/** The model (empty: the program's own choice). */
	readonly model: string;
}

/** What the picker draws. */
export interface ChatModelsState {
	readonly groups: readonly ChatModelGroup[];
	readonly problems: readonly string[];
	/** Whether udl answered, or failed to. */
	readonly loaded: boolean;
	readonly error: string | null;
}

/** What a picker draws before udl answered. */
export const NO_CHAT_MODELS: ChatModelsState = {
	groups: [],
	problems: [],
	loaded: false,
	error: null,
};

/** The picker's store. Refreshing it asks the machines and the services anew. */
export function chatModelsStore(
	ctx: UIContext,
	start: ChatModelsState = NO_CHAT_MODELS,
): Loaded<ChatModelsState> {
	const store = createStore<ChatModelsState>(() => start);
	let stopped = false;
	const read = async (again: boolean): Promise<void> => {
		try {
			const said = chatModelsOf(await ctx.call("orch_list_chat_models", again ? { again } : {}));
			if (!stopped) {
				store.setState({ ...said, loaded: true, error: null });
			}
		} catch (failure) {
			if (!stopped) {
				store.setState({ loaded: true, error: messageOf(failure) });
			}
		}
	};
	void read(false);
	return {
		store,
		refresh: () => read(true),
		stop: () => {
			stopped = true;
		},
	};
}

/** Whether two picks are the same program on the same machine, or the same model the same way. */
export function samePick(one: ChatPick, other: ChatPick | null): boolean {
	return (
		other !== null &&
		one.runner === other.runner &&
		one.host === other.host &&
		one.provider === other.provider &&
		one.model === other.model
	);
}

/** Where this browser keeps the last ones used. */
export const CHAT_MODELS_USED = "udl.orch.chat.models";
/** How many of them. */
const KEPT = 5;

const Used = shape({
	items: list(shape({ runner: text, host: text, provider: text, model: text })),
});

/** The last ones used in this browser, the newest first. */
export function usedPicks(): ChatPick[] {
	try {
		const value: unknown = JSON.parse(localStorage.getItem(scopedKey(CHAT_MODELS_USED)) ?? "[]");
		return [...Used.parse({ items: value }).items].slice(0, KEPT);
	} catch {
		// (Nothing readable is kept, or the browser keeps nothing.)
		return [];
	}
}

/** Keep `pick` as the last one used. */
export function keepPick(pick: ChatPick): void {
	const rest = usedPicks().filter((one) => !samePick(pick, one));
	try {
		localStorage.setItem(
			scopedKey(CHAT_MODELS_USED),
			JSON.stringify([pick, ...rest].slice(0, KEPT)),
		);
	} catch {
		// (Private mode: the choice lasts this visit.)
	}
}

/** The group and the choice `pick` names, when udl still offers it. */
export function offered(
	groups: readonly ChatModelGroup[],
	pick: ChatPick | null,
): { readonly group: ChatModelGroup; readonly choice: ChatModelGroup["choices"][number] } | null {
	if (pick === null) {
		return null;
	}
	for (const group of groups) {
		if (!group.ready || group.runner !== pick.runner || group.host !== pick.host) {
			continue;
		}
		const choice = group.choices.find(
			(one) =>
				one.model === pick.model && (pick.runner !== "" || one.providers.includes(pick.provider)),
		);
		if (choice !== undefined) {
			return { group, choice };
		}
	}
	return null;
}

/**
 * What a chat begins with: the last one used that is still offered, else the first subscription
 * that is signed in. A model that costs money is never chosen by itself.
 */
export function firstPick(
	groups: readonly ChatModelGroup[],
	used: readonly ChatPick[],
): ChatPick | null {
	const last = used.find((one) => offered(groups, one) !== null);
	if (last !== undefined) {
		return last;
	}
	const plan = groups.find((one) => one.kind === "subscription" && one.ready);
	const choice = plan?.choices.find((one) => one.costs_money !== true);
	return plan === undefined || choice === undefined
		? null
		: { runner: plan.runner, host: plan.host, provider: "", model: choice.model };
}
