import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { pageCrumbs } from "../crumbs";
import { useBoard } from "../hooks";
import { Page, Said } from "../page";
import { Contents, entryOf } from "../sections";

import { AgentsPane } from "./agents";
import { assigned, drop } from "./drops";
import { FeaturesPane } from "./features";
import { filtersOf } from "./filters";
import { Filters } from "./filtersRow";
import { type State, StateBoard } from "./states";
import { SuggestedPane } from "./suggested";

/** What the board is made of, in its order (29.14's contents list). */
const ENTRIES = [
	entryOf("features", "Features"),
	entryOf("agents", "Agents"),
	entryOf("suggested", "Suggested"),
];

/** What a task is filtered by: its states, and text in its title. */
function matches(
	task: { readonly state: string; readonly title: string },
	states: readonly State[],
	text: string,
): boolean {
	if (states.length > 0 && !states.some((one) => one === task.state)) {
		return false;
	}
	return text === "" || task.title.toLowerCase().includes(text.toLowerCase());
}

/**
 * The board (29.4): three panes — the features and their tasks, an agent a column with its
 * queue, and what is suggested next — or, by state (45.1), a column per state. The filters are
 * in the URL, so a filtered board is a page someone can send.
 */
export const BoardPage: Component<RouteProps> = ({ ctx, search }) => {
	const { project, features, tasks, agents, suggestions, merge, progress, error, refresh } =
		useBoard(ctx, search.project ?? "");
	const { states, text, view } = filtersOf(search);
	const shown = tasks.filter((task) => matches(task, states, text));
	// (A suggestion is a task too, so the same filters apply: it is one nothing has started.)
	const suggested = suggestions.filter((one) =>
		matches({ state: "open", title: one.title }, states, text),
	);
	const reading = project === "" && error === null;
	return (
		<Page ctx={ctx} crumbs={pageCrumbs("Board")} title="Board">
			{error !== null && <p className="text-error">{error}</p>}
			{reading && <Said>Reading the board…</Said>}
			{!reading && error === null && view === "panes" && (
				<Contents entries={ENTRIES} page="board" />
			)}
			{!reading && error === null && (
				<>
					<Filters navigate={ctx.navigate} search={search} />
					{view === "states" ? (
						<div className="flex flex-col gap-4" id="states">
							{shown.length === 0 && (states.length > 0 || text !== "") && (
								<Said>Nothing matches that.</Said>
							)}
							<StateBoard
								agents={agents}
								ctx={ctx}
								merge={merge}
								project={project}
								refresh={refresh}
								tasks={shown}
							/>
						</div>
					) : (
						<div className="grid gap-4 lg:grid-cols-3">
							<div className="flex flex-col gap-4 lg:col-span-2" id="features">
								{shown.length === 0 && (states.length > 0 || text !== "") && (
									<Said>Nothing matches that.</Said>
								)}
								<FeaturesPane
									agents={agents}
									ctx={ctx}
									features={features}
									merge={merge}
									onAssign={(key, agent) => {
										void assigned(ctx, key, agent, project, refresh);
									}}
									progress={progress}
									project={project}
									refresh={refresh}
									tasks={shown}
								/>
							</div>
							<div className="flex flex-col gap-4">
								<AgentsPane
									agents={agents}
									ctx={ctx}
									progress={progress}
									project={project}
									refresh={refresh}
									tasks={tasks}
								/>
								<SuggestedPane
									onQueue={(suggestion) => {
										// (The same drop a drag makes: a suggestion whose need is only
										// `ready` asks "Stack on #N?" before it is queued.)
										void drop(
											ctx,
											{ kind: "suggestion", suggestion },
											{ kind: "agent", agent: suggestion.agent },
											project,
											refresh,
										);
									}}
									suggestions={suggested}
								/>
							</div>
						</div>
					)}
				</>
			)}
		</Page>
	);
};
