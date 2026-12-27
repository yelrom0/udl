import type { UIContext } from "@udl/ui-sdk";
import { createStore } from "zustand/vanilla";
import { asArray, asObject, asText, messageOf } from "../json";
import { type Found, foundOf } from "../model";
import type { Loaded } from "./inbox";
import { coalesced, onChanges } from "./once";

/** What the search store holds: what was asked, what it found (null until the first answer
 * lands), and what asking failed with. */
export interface SearchState {
	readonly project: string;
	readonly query: string;
	readonly tasks: readonly Found[] | null;
	readonly error: string | null;
}

/**
 * A search (29.15), read when the store is made — the page makes one per query — and again when
 * a task changes, so what a search found stays true while the page is open.
 */
export function searchStore(ctx: UIContext, query: string, project = ""): Loaded<SearchState> {
	const store = createStore<SearchState>(() => ({
		project: "",
		query,
		tasks: null,
		error: null,
	}));
	let stopped = false;
	const reads = coalesced(
		async () => {
			if (query.trim() === "") {
				// (Nothing asked finds nothing: an empty query would be every task, which is not a
				// search — the page says how to ask instead.)
				store.setState({ tasks: [], error: null });
				return;
			}
			try {
				const value = await ctx.call("orch_search", {
					query,
					...(project === "" ? {} : { project }),
				});
				if (!stopped) {
					const body = asObject(value);
					store.setState({
						project: asText(body.project),
						query: asText(body.query),
						tasks: asArray(body.tasks).map(foundOf),
						error: null,
					});
				}
			} catch (error) {
				if (!stopped) {
					store.setState({ error: messageOf(error) });
				}
			}
		},
		undefined,
		true,
	);
	const unsubscribe = onChanges(
		ctx,
		["orch_task", "orch_feature", "orch_link", "orch_project"],
		() => project || store.getState().project,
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
