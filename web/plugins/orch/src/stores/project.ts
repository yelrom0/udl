/**
 * The project a person chose for a workspace (45.12), and the rules for the project a page
 * works in. The choice is kept in the browser's own store under a key of the workspace's, so
 * this tab keeps it and a new tab starts with it (45.11's keys).
 */

import type { JsonValue } from "@udl/ui-sdk";
import { useSyncExternalStore } from "react";
import { asArray, asObject, asText } from "../json";
import { scopedKey } from "../workspace";

/** Where the chosen project is kept, per workspace. */
const KEY = "udl.orch.project";

const listeners = new Set<() => void>();

/** The project chosen in this workspace, or "" when there is none. */
export function selectedProject(): string {
	try {
		return localStorage.getItem(scopedKey(KEY)) ?? "";
	} catch {
		return "";
	}
}

/** Choose a project for this workspace (an empty name forgets the choice). */
export function chooseProject(name: string): void {
	try {
		if (name === "") {
			localStorage.removeItem(scopedKey(KEY));
		} else {
			localStorage.setItem(scopedKey(KEY), name);
		}
	} catch {
		// (A store that refuses still lets the pages of this tab use what is chosen.)
	}
	for (const listener of listeners) {
		listener();
	}
}

/** Be told when the chosen project changes; the answer stops it. */
export function subscribeProject(listener: () => void): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}

/** The project chosen in this workspace, followed by React. */
export function useSelectedProject(): string {
	return useSyncExternalStore(subscribeProject, selectedProject, selectedProject);
}

let projectCount = 0;
const countListeners = new Set<() => void>();

/** Remember how many projects the person may see, so links and addresses leave out `?project=` with one. */
export function setProjectCount(count: number): void {
	if (projectCount === count) {
		return;
	}
	projectCount = count;
	for (const listener of countListeners) {
		listener();
	}
}

/** How many projects the person may see, followed by React. */
export function useProjectCount(): number {
	return useSyncExternalStore(
		(listener) => {
			countListeners.add(listener);
			return () => {
				countListeners.delete(listener);
			};
		},
		() => projectCount,
		() => projectCount,
	);
}

/** Whether there is more than one project to choose from. */
export function hasProjectChoice(): boolean {
	return projectCount > 1;
}

/** The `?project=<name>` part of a link, when there is a project to choose from. */
export function projectQuery(project: string): string {
	return project !== "" && hasProjectChoice() ? `?project=${encodeURIComponent(project)}` : "";
}

/** A project as the pages and the menu need it: its name and how it is shown. */
export interface ProjectOption {
	readonly name: string;
	readonly title: string;
}

/** The projects `orch_list_projects` answers, by name. */
export function projectsOf(answer: JsonValue): readonly ProjectOption[] {
	const found: ProjectOption[] = [];
	for (const item of asArray(asObject(answer).projects)) {
		const one = asObject(item);
		const name = asText(one.name).trim();
		if (name === "") {
			continue;
		}
		found.push({ name, title: asText(one.title).trim() || name });
	}
	return found.sort((left, right) =>
		left.name < right.name ? -1 : left.name > right.name ? 1 : 0,
	);
}

/** The routes that say themselves what they are of, and so need no project of the page's. */
const SELF_CONTAINED: readonly string[] = ["tasks/$key", "features/$key", "agents/$name"];

/** Whether a page at `path` (a route of the plugin's) works in a project. */
export function needsProject(path: string): boolean {
	return !SELF_CONTAINED.includes(path);
}

/** The route a page path of this plugin's is on (`/p/orch/tasks/1.1` is `tasks/$key`), or "". */
export function routeOfPath(path: string): string {
	const match = /^\/p\/orch(?:\/(.*))?$/.exec(path);
	const rest = match?.[1] ?? "";
	const parts = rest.split("/").filter((one) => one !== "");
	if (parts.length === 0) {
		return "";
	}
	const first = parts[0] ?? "";
	if (parts.length === 1) {
		return first;
	}
	if (first === "tasks" || first === "features") {
		return `${first}/$key`;
	}
	if (first === "agents") {
		return "agents/$name";
	}
	if (first === "questions") {
		return "questions/$key";
	}
	return parts.join("/");
}

/**
 * Put `project` into the address without a new step in the history (45.12): the page a person
 * opens without a project in its address gets one written down for copying and reloading.
 */
export function putProjectInAddress(project: string): void {
	try {
		const url = new URL(window.location.href);
		if (url.searchParams.get("project") === project) {
			return;
		}
		url.searchParams.set("project", project);
		window.history.replaceState(
			window.history.state,
			"",
			`${url.pathname}${url.search}${url.hash}`,
		);
	} catch {
		// (An address that cannot be written leaves the page working with the project it has.)
	}
}
