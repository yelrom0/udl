import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { asArray, asObject, asText, messageOf } from "../json";
import { type Runner, runnersOf } from "../model";
import type { Loaded } from "./inbox";

/** What an editor reads: the harnesses, and what a host could not say about its own. */
export interface RunnersState {
	readonly items: readonly Runner[];
	/** What udl could not ask, one line each (a host that is down, say). */
	readonly problems: readonly string[];
	/** Whether a host answered at all: with none, an editor takes the runner's name as text. */
	readonly answered: boolean;
	readonly loaded: boolean;
	readonly error: string | null;
}

/**
 * The harnesses a person may name for an agent, as `orch_list_runners` answers them (25.11).
 *
 * `host` names the host to ask: a chat asks its own (29.12), because asking for none lists the
 * hosts udl has records of, and `local` is only made when it is asked for by name.
 */
export function runnersStore(ctx: UIContext, host?: string): Loaded<RunnersState> {
	const store = createStore<RunnersState>(() => ({
		items: [],
		problems: [],
		answered: false,
		loaded: false,
		error: null,
	}));
	let stopped = false;
	const read = async (): Promise<void> => {
		try {
			const answer = asObject(
				await ctx.call("orch_list_runners", host === undefined ? {} : { host }),
			);
			if (!stopped) {
				store.setState({
					items: runnersOf(answer),
					problems: asArray(answer.problems).map((one) => asText(one)),
					answered: true,
					loaded: true,
					error: null,
				});
			}
		} catch (failure) {
			// (A host that cannot be asked is not the editor's failure: it takes a name instead.)
			if (!stopped) {
				store.setState({ loaded: true, error: messageOf(failure) });
			}
		}
	};
	void read();
	return {
		store,
		refresh: read,
		stop: () => {
			stopped = true;
		},
	};
}

/**
 * The harnesses a chat may start on (62.19): every machine udl has records of, plus `local`
 * (which is made only when asked for by name). Each read is asked on its own, so a slow or down
 * machine doesn't hold up the others: what has answered can be chosen already, and one that
 * could not be asked is named with its reason.
 */
export function chatRunnersStore(ctx: UIContext): Loaded<RunnersState> {
	const store = createStore<RunnersState>(() => ({
		items: [],
		problems: [],
		answered: false,
		loaded: false,
		error: null,
	}));
	let stopped = false;
	let generation = 0;
	const read = async (): Promise<void> => {
		generation += 1;
		const mine = generation;
		const items = new Map<string, Runner>();
		const problems: string[] = [];
		let answered = false;
		let failed: string | null = null;
		let done = 0;
		const total = 2;
		const publish = (error: string | null): void => {
			if (stopped || mine !== generation) {
				return;
			}
			store.setState({
				items: [...items.values()],
				problems: [...problems],
				answered,
				loaded: done === total,
				error,
			});
		};
		const ask = async (host: string | undefined): Promise<void> => {
			try {
				const answer = asObject(
					await ctx.call("orch_list_runners", host === undefined ? {} : { host }),
				);
				if (stopped || mine !== generation) {
					return;
				}
				for (const one of runnersOf(answer)) {
					items.set(`${one.host}/${one.runner}`, one);
				}
				for (const problem of asArray(answer.problems).map((one) => asText(one))) {
					if (!problems.includes(problem)) {
						problems.push(problem);
					}
				}
				answered = true;
			} catch (failure) {
				if (stopped || mine !== generation) {
					return;
				}
				const reason = messageOf(failure);
				failed = reason;
				if (!problems.includes(reason)) {
					problems.push(reason);
				}
			}
			done += 1;
			publish(done === total && !answered ? failed : null);
		};
		publish(null);
		await Promise.all([ask(undefined), ask("local")]);
	};
	void read();
	return {
		store,
		refresh: read,
		stop: () => {
			stopped = true;
		},
	};
}
