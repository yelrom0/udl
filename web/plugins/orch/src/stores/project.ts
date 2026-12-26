/**
 * The project a person chose for a workspace (45.12), and the rules for the project a page
 * works in. The choice is kept in the browser's own store under a key of the workspace's, so
 * this tab keeps it and a new tab starts with it (45.11's keys).
 */

import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { useEffect, useSyncExternalStore } from "react";
import { asArray, asObject, asText, messageOf } from "../json";
import { scopedKey } from "../workspace";

/** Where the chosen project is kept, per workspace. */
const KEY = "udl.orch.project";

const listeners = new Set<() => void>();

/** What the browser's own store refused to keep, by the workspace's key (`""` is a choice
 * cleared while `removeItem` refused). Only those keys are held here; any other is read from
 * the store. */
const refused = new Map<string, string>();

/** The project chosen in this workspace, or "" when there is none. */
export function selectedProject(): string {
	const key = scopedKey(KEY);
	if (refused.has(key)) {
		return refused.get(key) ?? "";
	}
	try {
		return localStorage.getItem(key) ?? "";
	} catch {
		return "";
	}
}

/** The key a workspace's chosen project is kept under (`default` keeps the plain key). */
function projectKey(workspace: string | null): string {
	return workspace === null || workspace === "default" ? KEY : `${KEY}:${workspace}`;
}

/** Choose a project for a named workspace (the one a link is about to open, 45.17). */
export function chooseProjectIn(workspace: string, name: string): void {
	const key = projectKey(workspace);
	try {
		if (name === "") {
			localStorage.removeItem(key);
		} else {
			localStorage.setItem(key, name);
		}
		refused.delete(key);
	} catch {
		// (A store that refuses still lets the pages of this tab use what is chosen here.)
		refused.set(key, name);
	}
	for (const listener of listeners) {
		listener();
	}
}

/** Choose a project for this workspace (an empty name forgets the choice). */
export function chooseProject(name: string): void {
	const here = /^\/ui\/w\/([^/]+)/.exec(window.location.pathname)?.[1];
	let workspace: string | null = null;
	if (here !== undefined) {
		try {
			workspace = decodeURIComponent(here);
		} catch {
			workspace = here;
		}
	}
	chooseProjectIn(workspace ?? "default", name);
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

/** The projects the person may see, as the pages and the menu read them. */
export interface ProjectListState {
	readonly projects: readonly ProjectOption[];
	readonly loaded: boolean;
	readonly error: string | null;
}

const NO_LIST: ProjectListState = { projects: [], loaded: false, error: null };

let listState: ProjectListState = NO_LIST;
let listWorkspace = "";
let listGeneration = 0;
let listInFlight: Promise<void> | null = null;
let listRefs = 0;
let listCtx: UIContext | null = null;
let listOwner: UIContext | null = null;
let listEventStop: (() => void) | null = null;
const listListeners = new Set<() => void>();

/** The key the project list is kept under (the workspace's own). */
function listKey(): string {
	return scopedKey("udl.orch.projects");
}

/** Put a fresh list in the store and tell everyone who reads it. */
function setList(next: ProjectListState): void {
	listState = next;
	setProjectCount(next.projects.length);
	for (const listener of [...listListeners]) {
		listener();
	}
}

/** Start again with no list when the workspace changed (never the old workspace's list). */
function syncProjectWorkspace(): void {
	const key = listKey();
	if (key === listWorkspace) {
		return;
	}
	listWorkspace = key;
	listGeneration += 1;
	listInFlight = null;
	listState = NO_LIST;
	projectCount = 0;
}

/** Read the visible projects, sharing one read in flight between every reader. */
export function loadProjectList(ctx: UIContext, force = false): Promise<void> {
	syncProjectWorkspace();
	if (!force && listInFlight !== null) {
		return listInFlight;
	}
	const generation = ++listGeneration;
	const key = listWorkspace;
	const promise = (async () => {
		try {
			const answer = await ctx.call("orch_list_projects", {});
			if (generation !== listGeneration || key !== listWorkspace) {
				return;
			}
			setList({ projects: projectsOf(answer), loaded: true, error: null });
		} catch (error) {
			if (generation !== listGeneration || key !== listWorkspace) {
				return;
			}
			if (!listState.loaded) {
				setList({ projects: [], loaded: true, error: messageOf(error) });
			}
		} finally {
			if (generation === listGeneration) {
				listInFlight = null;
			}
		}
	})();
	listInFlight = promise;
	return promise;
}

/** Be told when the list changes (React's external store subscription). */
export function subscribeProjectList(listener: () => void): () => void {
	listListeners.add(listener);
	return () => {
		listListeners.delete(listener);
	};
}

/** Attach a reader to the shared list, and let it go when the last one leaves. */
function resetForCtx(ctx: UIContext): void {
	// (A new page context (another tab, or a test) starts with no list; the same one keeps it.)
	if (listRefs === 0 && listOwner !== ctx) {
		listOwner = ctx;
		listGeneration += 1;
		listInFlight = null;
		listState = NO_LIST;
		projectCount = 0;
	}
}

function attachProjectList(ctx: UIContext): () => void {
	syncProjectWorkspace();
	resetForCtx(ctx);
	listRefs += 1;
	listCtx = ctx;
	if (listEventStop === null) {
		listEventStop = ctx.events.subscribe("orch.project.changed", () => {
			if (listCtx !== null) {
				void loadProjectList(listCtx, true);
			}
		});
	}
	// (A reader that comes when the last answer was an error reads again: a failure does not
	// stick for as long as the header's menu keeps the list alive.)
	if ((!listState.loaded || listState.error !== null) && listInFlight === null) {
		void loadProjectList(ctx, false);
	}
	return () => {
		listRefs -= 1;
		if (listRefs === 0) {
			listEventStop?.();
			listEventStop = null;
			listCtx = null;
		}
	};
}

/**
 * The visible projects, shared by every page, the bell, the chat, the widget and the menu:
 * one read in flight, read again when the menu opens (by its caller) and when a project
 * changes. A reader that is not active (a page that needs no project) reads nothing.
 */
export function useProjectList(ctx: UIContext, active = true): ProjectListState {
	const key = listKey();
	syncProjectWorkspace();
	resetForCtx(ctx);
	const state = useSyncExternalStore(
		subscribeProjectList,
		() => listState,
		() => listState,
	);
	useEffect(() => {
		if (!active) {
			return;
		}
		void key;
		return attachProjectList(ctx);
	}, [ctx, active, key]);
	return state;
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
