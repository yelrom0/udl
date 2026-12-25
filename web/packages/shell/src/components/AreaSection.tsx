/**
 * What a placeholder page shows today (24.10): the generated page's operations for its area,
 * drawn in place — the same cards `/ui/p/udl` draws — so the area works before its own page is
 * built. The line under the heading says what the dedicated page will add, and links to the task
 * that builds it (named as the task, `19.2`, never as "Phase 19").
 *
 * Each area is its own set of operations (24.10's review): Downloads the download ones, Schedules
 * the scheduler's, and so on — never the whole of udl's, which is what `/ui/p/udl` is for. An
 * area with none says so.
 */

import { api } from "../api";
import { OperationsTab } from "../generated/Operations";
import type { GeneratedOperation, GeneratedPlugin } from "../generated/spec";
import { useGeneratedPlugin } from "../stores/generated";
import { basePath } from "../workspace";

export interface AreaSectionProps {
	readonly title: string;
	/** Which plugin's operations the area is: `udl`'s own, for every one of them. */
	readonly plugin?: string;
	/** The task that replaces this page, as udl names it (`19.2`). */
	readonly task: string;
	/** What the dedicated page will add. */
	readonly note: string;
	/** The area's operations, by name (from the operations' own names and groups, 24.10). */
	readonly operations: readonly string[];
}

export function AreaSection({ title, plugin = "udl", task, note, operations }: AreaSectionProps) {
	const generated = useGeneratedPlugin(plugin);
	const mine: readonly GeneratedOperation[] =
		generated === undefined
			? []
			: generated.operations.filter((one) => operations.includes(one.name));
	const shown: GeneratedPlugin | undefined =
		generated === undefined ? undefined : { ...generated, operations: mine };
	return (
		<section className="my-6 flex flex-col gap-4">
			<h1 className="text-2xl font-bold">{title}</h1>
			<p className="opacity-70">
				{note}{" "}
				<a className="link" href={`${basePath()}/p/orch/tasks/${task}`} data-task={task}>
					{`Task ${task}`}
				</a>
			</p>
			{shown === undefined ? (
				<p className="opacity-70">Reading what works here…</p>
			) : shown.operations.length === 0 ? (
				<p className="opacity-70">{`Nothing here yet: task ${task} builds this area's page.`}</p>
			) : (
				<OperationsTab api={api} plugin={shown} />
			)}
		</section>
	);
}
