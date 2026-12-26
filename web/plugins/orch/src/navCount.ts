/**
 * The number beside Questions in the menu (45.17): the chosen project's open questions, or
 * every project's while none is chosen. The bell, the inbox and the questions page all write
 * here, so whichever page is open the number is the same one.
 */

import type { UIContext } from "@udl/ui-sdk";
import { selectedProject, subscribeProject } from "./stores/project";
import { openWorkspace } from "./workspace";

/** Open question counts by project, per workspace. */
const counts = new Map<string, Map<string, number>>();
let owner: UIContext | null = null;
let watching = false;

function apply(): void {
	if (owner === null) {
		return;
	}
	const inWorkspace = counts.get(openWorkspace());
	const chosen = selectedProject();
	const total =
		chosen !== ""
			? (inWorkspace?.get(chosen) ?? 0)
			: [...(inWorkspace?.values() ?? [])].reduce((sum, one) => sum + one, 0);
	owner.setNavCount("questions", total === 0 ? null : total);
}

function watch(): void {
	if (watching) {
		return;
	}
	watching = true;
	subscribeProject(() => apply());
}

/** Replace every project's count for the open workspace (the bell knows them all). */
export function setQuestionCounts(ctx: UIContext, next: ReadonlyMap<string, number>): void {
	owner = ctx;
	counts.set(openWorkspace(), new Map(next));
	watch();
	apply();
}

/** Set one project's count in the open workspace. */
export function setQuestionCount(ctx: UIContext, project: string, open: number): void {
	owner = ctx;
	const workspace = openWorkspace();
	const inWorkspace = counts.get(workspace) ?? new Map<string, number>();
	inWorkspace.set(project, open);
	counts.set(workspace, inWorkspace);
	watch();
	apply();
}
