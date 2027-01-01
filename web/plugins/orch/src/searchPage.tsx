import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { pageCrumbs } from "./crumbs";
import { usePageProject, useSearch } from "./hooks";
import { KeyLink } from "./keyLink";
import { Page, Said } from "./page";
import { queryOf } from "./search";
import { TagChips } from "./tagChip";

/** What a found task's state is called, in a line (`in_progress` is a person's words). */
const WORDS: Readonly<Record<string, string>> = {
	open: "open",
	queued: "queued",
	in_progress: "in progress",
	blocked: "blocked",
	ready: "ready",
	merged: "merged",
	held: "held",
	done: "done",
};

/**
 * The search page (29.15): what `?q=` asks for — a task's key or a word of its title, or
 * `tag:<name>` for what is tagged so — each result a link to its task, its feature and its
 * state beside it. A search is in the URL, so it can be sent or bookmarked.
 */
export const SearchPage: Component<RouteProps> = ({ ctx, search }) => {
	const query = queryOf(search);
	const page = usePageProject(ctx, "search", search, true);
	const ready = page.loaded && page.error === null && !page.none;
	const { tasks: readTasks, error } = useSearch(ctx, query, page.project, ready);
	const tasks = page.none ? [] : readTasks;
	const shownError = page.none ? null : (page.error ?? error);
	const reading = shownError === null && !page.none && (tasks === null || !page.loaded);
	return (
		<Page
			crumbs={pageCrumbs(query === "" ? "Search" : `Search: ${query}`)}
			ctx={ctx}
			query={query}
			title={query === "" ? "Search" : `Search: ${query}`}
		>
			{shownError !== null && <p className="text-error">{shownError}</p>}
			{query === "" && (
				<Said>
					Type a task's key, a word of its title, or <code>tag:bug</code> for what is tagged so.
				</Said>
			)}
			{reading && <Said>Reading what it finds…</Said>}
			{tasks !== null && query !== "" && tasks.length === 0 && <Said>Nothing says {query}.</Said>}
			{tasks !== null && tasks.length > 0 && (
				<ul className="flex flex-col gap-1" aria-label="Results">
					{tasks.map((task) => (
						<li key={task.key} className="flex flex-wrap items-baseline gap-2">
							<KeyLink kind="task" label={task.key} project={page.project} title={task.title} />
							<span className="text-xs opacity-70">
								{task.feature === "" ? "" : `feature ${task.feature} · `}
								{WORDS[task.state] ?? task.state}
							</span>
							<TagChips tags={task.tags} />
						</li>
					))}
				</ul>
			)}
		</Page>
	);
};
