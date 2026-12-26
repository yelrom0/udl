import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useState } from "react";
import { pageCrumbs } from "../crumbs";
import { useBoard, usePageProject } from "../hooks";
import { Page, Said } from "../page";
import { Contents, entryOf } from "../sections";

import { AgentsPane } from "./agents";
import { assigned, drop } from "./drops";
import { FeaturesPane } from "./features";
import { Filters } from "./filtersRow";
import { SuggestedPane } from "./suggested";

/** What the board is made of, in its order (29.14's contents list). */
const ENTRIES = [
	entryOf("features", "Features"),
	entryOf("agents", "Agents"),
	entryOf("suggested", "Suggested"),
];

/** What a task is filtered by: its state, and text in its title. */
function matches(
	task: { readonly state: string; readonly title: string },
	state: string,
	text: string,
): boolean {
	if (state !== "" && task.state !== state) {
		return false;
	}
	return text === "" || task.title.toLowerCase().includes(text.toLowerCase());
}

/**
 * The board (29.4): three panes — the features and their tasks, an agent a column with its
 * queue, and what is suggested next. The filters are in the URL, so a filtered board is a page
 * someone can send.
 */
export const BoardPage: Component<RouteProps> = ({ ctx, search }) => {
	const page = usePageProject(ctx, "board", search, true);
	const ready = page.loaded && page.error === null && !page.none;
	const {
		project,
		features,
		tasks,
		agents,
		suggestions,
		merge,
		progress,
		error,
		refresh,
		arrived,
		partErrors,
	} = useBoard(ctx, page.project, ready);
	const { state, text } = { state: search.state ?? "", text: search.text ?? "" };
	const shown = tasks.filter((task) => matches(task, state, text));
	// (A suggestion is a task too, so the same filters apply: it is one nothing has started.)
	const suggested = suggestions.filter((one) =>
		matches({ state: "open", title: one.title }, state, text),
	);
	const shownError = page.none ? null : (page.error ?? error);
	const hasContent = project !== "" || features.length > 0 || tasks.length > 0 || agents.length > 0;
	const [waited, setWaited] = useState(false);
	useEffect(() => {
		if (hasContent) {
			return;
		}
		const timer = window.setTimeout(() => {
			setWaited(true);
		}, 150);
		return () => {
			window.clearTimeout(timer);
		};
	}, [hasContent]);
	const reading = shownError === null && !page.none && !hasContent && waited;
	return (
		<Page ctx={ctx} crumbs={pageCrumbs("Board")} title="Board">
			{shownError !== null && <p className="text-error">{shownError}</p>}
			{reading && <Said>Reading the board…</Said>}
			{!reading && shownError === null && <Contents entries={ENTRIES} page="board" />}
			{!reading && shownError === null && (
				<>
					<Filters navigate={ctx.navigate} search={search} />
					<div className="grid gap-4 lg:grid-cols-3">
						<div className="flex min-w-0 flex-col gap-4 lg:col-span-2" id="features">
							{shown.length === 0 && (state !== "" || text !== "") && (
								<Said>Nothing matches that.</Said>
							)}
							<FeaturesPane
								agents={agents}
								arrived={arrived}
								ctx={ctx}
								features={features}
								merge={merge}
								partErrors={partErrors}
								onAssign={(key, agent) => {
									void assigned(ctx, key, agent, project, refresh);
								}}
								progress={progress}
								project={project}
								refresh={refresh}
								tasks={shown}
							/>
						</div>
						<div className="flex min-w-0 flex-col gap-4">
							<AgentsPane
								agents={agents}
								arrived={arrived}
								ctx={ctx}
								partErrors={partErrors}
								progress={progress}
								project={project}
								refresh={refresh}
								tasks={tasks}
							/>
							<SuggestedPane
								arrived={arrived}
								partErrors={partErrors}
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
				</>
			)}
		</Page>
	);
};
