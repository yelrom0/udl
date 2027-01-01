/**
 * The number beside Questions in the menu (45.17): every open question that waits on the person,
 * in every workspace and project (45.41), so it is the number of the header's icon. The bell, the
 * inbox and the questions page all write here, so whichever page is open the number is the same.
 */

import type { UIContext } from "@udl/ui-sdk";
import { openWorkspace } from "./workspace";

/** Open question counts, by workspace and then project. */
let counts = new Map<string, Map<string, number>>();

function apply(ctx: UIContext): void {
	const total = [...counts.values()]
		.flatMap((projects) => [...projects.values()])
		.reduce((sum, one) => sum + one, 0);
	ctx.setNavCount("questions", total === 0 ? null : total);
}

/** Replace every count (the bell knows them all), from where each open question is. */
export function setQuestionCounts(
	ctx: UIContext,
	questions: readonly { readonly workspace: string; readonly project: string }[],
): void {
	counts = new Map();
	for (const { workspace, project } of questions) {
		const projects = counts.get(workspace) ?? new Map<string, number>();
		projects.set(project, (projects.get(project) ?? 0) + 1);
		counts.set(workspace, projects);
	}
	apply(ctx);
}

/** Set one project's count in the open workspace. */
export function setQuestionCount(ctx: UIContext, project: string, open: number): void {
	const workspace = openWorkspace();
	const projects = counts.get(workspace) ?? new Map<string, number>();
	projects.set(project, open);
	counts.set(workspace, projects);
	apply(ctx);
}
