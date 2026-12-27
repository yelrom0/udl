import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { asArray, asFlag, asObject, asText, messageOf } from "../json";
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
	readonly renewing: boolean;
	readonly error: string | null;
}

const RENEW_MS = 3000;
const RENEW_AT_MOST = 10;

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
		renewing: false,
		error: null,
	}));
	let stopped = false;
	let timer: ReturnType<typeof setTimeout> | undefined;
	let renewals = 0;
	const read = async (again = true): Promise<void> => {
		if (again) renewals = 0;
		try {
			const answer = asObject(
				await ctx.call("orch_list_runners", host === undefined ? {} : { host }),
			);
			if (stopped) return;
			const renewing = asFlag(answer.renewing);
			store.setState({
				items: runnersOf(answer),
				problems: asArray(answer.problems).map((one) => asText(one)),
				answered: true,
				loaded: !renewing,
				renewing,
				error: null,
			});
			if (renewing && renewals < RENEW_AT_MOST) {
				renewals += 1;
				if (timer !== undefined) clearTimeout(timer);
				timer = setTimeout(() => {
					timer = undefined;
					void read(false);
				}, RENEW_MS);
			}
		} catch (failure) {
			// (A host that cannot be asked is not the editor's failure: it takes a name instead.)
			if (!stopped) {
				store.setState({ loaded: true, renewing: false, error: messageOf(failure) });
			}
		}
	};
	void read();
	return {
		store,
		refresh: () => read(true),
		stop: () => {
			stopped = true;
			if (timer !== undefined) clearTimeout(timer);
			timer = undefined;
		},
	};
}

/**
 * The harnesses a chat may start on (62.19): every machine `list_hosts` names, plus `local`
 * (once, when the list has it too; it is made only when asked for by name). Each machine is
 * asked on its own, at the same time, so a slow or down machine doesn't hold up the others:
 * what has answered can be chosen already, and one that could not be asked is named with its
 * reason. When `list_hosts` itself fails (an older udl), the read asks without a host and for
 * `local`, as before.
 */
export function chatRunnersStore(ctx: UIContext): Loaded<RunnersState> {
	const store = createStore<RunnersState>(() => ({
		items: [],
		problems: [],
		answered: false,
		loaded: false,
		renewing: false,
		error: null,
	}));
	let stopped = false;
	let generation = 0;
	let timer: ReturnType<typeof setTimeout> | undefined;
	let renewals = 0;
	const read = async (again = true): Promise<void> => {
		if (again) renewals = 0;
		generation += 1;
		const mine = generation;
		const items = new Map<string, Runner>();
		const problems: string[] = [];
		let answered = false;
		let renewing = false;
		let failed: string | null = null;
		let done = 0;
		let total = 0;
		let started = false;
		const publish = (error: string | null): void => {
			if (stopped || mine !== generation) {
				return;
			}
			store.setState({
				items: [...items.values()],
				problems: [...problems],
				answered,
				loaded: started && done === total && !renewing,
				renewing,
				error,
			});
			if (started && done === total && renewing && renewals < RENEW_AT_MOST) {
				renewals += 1;
				if (timer !== undefined) clearTimeout(timer);
				timer = setTimeout(() => {
					timer = undefined;
					void read(false);
				}, RENEW_MS);
			}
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
				renewing = renewing || asFlag(answer.renewing);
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
		let machines: string[] | null = null;
		try {
			const listed = asObject(await ctx.call("list_hosts", {}));
			if (stopped || mine !== generation) {
				return;
			}
			if (Array.isArray(listed.hosts)) {
				machines = [];
				for (const raw of listed.hosts) {
					const name = asText(asObject(raw).name);
					if (name !== "" && !machines.includes(name)) {
						machines.push(name);
					}
				}
			}
		} catch {
			machines = null;
		}
		if (stopped || mine !== generation) {
			return;
		}
		if (machines === null) {
			total = 2;
			started = true;
			publish(null);
			await Promise.all([ask(undefined), ask("local")]);
			return;
		}
		if (!machines.includes("local")) {
			machines.push("local");
		}
		total = machines.length;
		started = true;
		publish(null);
		await Promise.all(machines.map((host) => ask(host)));
	};
	void read();
	return {
		store,
		refresh: () => read(true),
		stop: () => {
			stopped = true;
			if (timer !== undefined) clearTimeout(timer);
			timer = undefined;
		},
	};
}
