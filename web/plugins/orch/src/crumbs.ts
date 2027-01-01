/**
 * Where a reader is, from the plugin's home down (29.13): the inbox is the home (its first nav
 * entry), then a page's own way in — a project, its feature, a task; Q&A, a question; the agents,
 * an agent. Every crumb but the last is a link, so a page three deep steps back up in two clicks.
 */

import type { Crumb } from "./page";
import { projectQuery } from "./stores/project";
import { workspaceHref } from "./workspace";

/** Where a page of this plugin is drawn. */
export function at(route: string): string {
	return workspaceHref(`/ui/p/orch/${route}`);
}

/** The plugin's home: the inbox, the page a person reads first. */
export const HOME = "Inbox";

/** A project's own page: the board, opened on that project (never whichever udl defaults to). */
export function projectPage(project: string): string {
	return `${at("board")}${projectQuery(project)}`;
}

/** A page's crumbs: the home, then what was walked; the last is the page itself, never a link. */
export function trail(...walked: Crumb[]): readonly Crumb[] {
	// (On the home page itself the home is the page: one crumb, and no link to where you are.)
	return [{ label: HOME, href: walked.length === 0 ? undefined : at("inbox") }, ...walked];
}

/** A page of the home's own (the board, the progress, the merge list…): the home, then it. */
export function pageCrumbs(label: string): readonly Crumb[] {
	return trail({ label });
}

/** A feature whose key and title a page knows, and the project it is in. */
export interface Named {
	readonly key: string;
	readonly title: string;
	readonly project: string;
}

/** A task's way in: the home, its project, its feature, then the task with its title. */
export function taskCrumbs(
	key: string,
	title: string | null,
	feature: Named | null,
): readonly Crumb[] {
	const walked: Crumb[] = [];
	if (feature !== null) {
		walked.push({ label: feature.project, href: projectPage(feature.project) });
		walked.push({
			label: `Feature ${feature.key} ${feature.title}`,
			href: `${at(`features/${encodeURIComponent(feature.key)}`)}${projectQuery(feature.project)}`,
		});
	}
	walked.push({ label: `Task ${key}${title === null ? "" : ` ${title}`}` });
	return trail(...walked);
}

/** A feature's way in: the home, its project, then the feature with its title. */
export function featureCrumbs(
	key: string,
	feature: { readonly title: string; readonly project: string } | null,
): readonly Crumb[] {
	const walked: Crumb[] = [];
	if (feature !== null) {
		walked.push({ label: feature.project, href: projectPage(feature.project) });
	}
	walked.push({ label: `Feature ${key}${feature === null ? "" : ` ${feature.title}`}` });
	return trail(...walked);
}

/** A question's way in: the home, Q&A, then the question with its title. */
export function questionCrumbs(key: string, title: string | null): readonly Crumb[] {
	return trail(
		{ label: "Q&A", href: at("questions") },
		{ label: `${key}${title === null ? "" : ` ${title}`}` },
	);
}

/** An agent's way in: the home, the agents, then the agent. */
export function agentCrumbs(name: string): readonly Crumb[] {
	// (A page opened before it has read the agent says "Agent", as its heading does.)
	return trail({ label: "Agents", href: at("agents") }, { label: name === "" ? "Agent" : name });
}
