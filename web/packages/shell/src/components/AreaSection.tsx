/**
 * What a placeholder page shows today (24.10): the generated page's operations for its area,
 * drawn in place — the same cards `/ui/p/udl` draws — so the area works before its own page is
 * built. The line under the heading says what the dedicated page will add, and links to the task
 * that builds it (named as the task, `19.2`, never as "Phase 19").
 */

import { api } from "../api";
import { OperationsTab } from "../generated/Operations";
import { useGeneratedPlugin } from "../stores/generated";

export interface AreaSectionProps {
	readonly title: string;
	/** Which plugin's operations the area is: `udl`'s own, for every one of them. */
	readonly plugin?: string;
	/** The task that replaces this page, as udl names it (`19.2`). */
	readonly task: string;
	/** What the dedicated page will add. */
	readonly note: string;
}

export function AreaSection({ title, plugin = "udl", task, note }: AreaSectionProps) {
	const generated = useGeneratedPlugin(plugin);
	return (
		<section className="my-6 flex flex-col gap-4">
			<h1 className="text-2xl font-bold">{title}</h1>
			<p className="opacity-70">
				{note}{" "}
				<a className="link" href={`/ui/p/orch/tasks/${task}`} data-task={task}>
					{`Task ${task}`}
				</a>
			</p>
			{generated === undefined ? (
				<p className="opacity-70">Reading what works here…</p>
			) : (
				<OperationsTab api={api} plugin={generated} />
			)}
		</section>
	);
}
