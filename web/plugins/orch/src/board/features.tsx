import type { UIContext } from "@udl/ui-sdk";
import { useState } from "react";
import { LinkChip } from "../linkChip";
import {
	type Agent,
	type Feature,
	type MergeList,
	type Progress,
	type ProgressCount,
	progressBar,
	progressWords,
	type Task,
} from "../model";
import { Section } from "../sections";
import { SizeChip } from "../sizeChip";
import { projectQuery } from "../stores/project";
import { TagChips } from "../tagChip";
import { workspaceHref } from "../workspace";
import { carry, carrying, drop } from "./drops";

/** Where a task's own page is (`29.5` draws it). */
function pageOf(key: string, project: string): string {
	return `${workspaceHref(`/ui/p/orch/tasks/${encodeURIComponent(key)}`)}${projectQuery(project)}`;
}

/** The pull a task's card shows while it is open: its URL, from the merge list (Q-8). */
function pullOf(merge: MergeList, task: string): string | null {
	for (const row of [...merge.ready, ...merge.coming, ...merge.held]) {
		if (row.task === task && row.url !== "") {
			return row.url;
		}
	}
	return null;
}

/** "Assign to…", for a keyboard and a pointer alike: the same call a drop makes. */
function AssignMenu({
	agents,
	onAssign,
}: {
	readonly agents: readonly Agent[];
	readonly onAssign: ((agent: string) => void) | undefined;
}) {
	const [open, setOpen] = useState(false);
	return (
		<div className="relative">
			<button
				aria-expanded={open}
				aria-haspopup="menu"
				className="btn btn-ghost btn-xs"
				onClick={() => {
					setOpen((was) => !was);
				}}
				type="button"
			>
				Assign to…
			</button>
			{open && (
				<div
					className="menu menu-sm absolute right-0 z-10 rounded-box bg-base-100 shadow"
					role="menu"
				>
					{agents.map((agent) => (
						<button
							key={agent.name}
							onClick={() => {
								setOpen(false);
								onAssign?.(agent.name);
							}}
							role="menuitem"
							type="button"
						>
							{agent.name}
						</button>
					))}
				</div>
			)}
		</div>
	);
}

/** One task, as the features pane draws it: its key, what it is, where it is, its size, its PR. */
function TaskCard({
	task,
	project,
	merge,
	agents,
	onAssign,
}: {
	readonly task: Task;
	readonly project: string;
	readonly merge: MergeList;
	readonly agents: readonly Agent[];
	readonly onAssign: ((task: string, agent: string) => void) | undefined;
}) {
	const pull = pullOf(merge, task.key);
	return (
		<article
			aria-label={`${task.key} ${task.title}`}
			className="flex flex-wrap items-center gap-2 rounded-lg border border-base-content/20 bg-base-100 p-2"
			draggable
			onDragEnd={() => {
				carry(null);
			}}
			onDragStart={() => {
				carry({ kind: "task", key: task.key });
			}}
		>
			<a
				className="link link-hover min-w-0 flex-1 truncate text-sm"
				href={pageOf(task.key, project)}
			>
				<span className="font-mono">{task.key}</span> {task.title}
			</a>
			<SizeChip size={task.size} />
			<TagChips tags={task.tags} />
			<span className="badge badge-sm badge-ghost">{task.state}</span>
			{pull !== null && <LinkChip kind="pull" url={pull} />}
			<AssignMenu
				agents={agents}
				onAssign={(agent) => {
					onAssign?.(task.key, agent);
				}}
			/>
		</article>
	);
}

/** One feature: its bar (Q-8), and its tasks. */
function FeatureBlock({
	feature,
	project,
	tasks,
	tasksArrived,
	progressArrived,
	merge,
	progress,
	agents,
	onAssign,
}: {
	readonly feature: Feature;
	readonly project: string;
	readonly tasks: readonly Task[];
	readonly tasksArrived: boolean;
	readonly progressArrived: boolean;
	readonly merge: MergeList;
	readonly progress: Progress;
	readonly agents: readonly Agent[];
	readonly onAssign: ((task: string, agent: string) => void) | undefined;
}) {
	const points: ProgressCount = progress.features.find((one) => one.key === feature.key) ?? {
		tasks: null,
		tasks_merged: 0,
		unsized: 0,
		points: 0,
		merged: 0,
	};
	const bar = progressBar(points);
	const words = progressWords(points);
	const mine = tasks.filter((task) => task.feature === feature.key);
	return (
		<section
			aria-label={`${feature.key} · ${feature.title}`}
			className="flex flex-col gap-2 rounded-xl border border-base-content/20 p-3"
		>
			<details open>
				<summary className="flex flex-wrap items-baseline gap-2">
					<h2 className="text-base font-semibold">
						<a
							className="link link-hover"
							href={`${workspaceHref(`/ui/p/orch/features/${encodeURIComponent(feature.key)}`)}${projectQuery(project)}`}
						>
							<span className="font-mono">{feature.key}</span> {feature.title}
						</a>
					</h2>
					{progressArrived && words !== null && <span className="text-xs opacity-70">{words}</span>}
				</summary>
				{progressArrived && bar !== null && (
					<progress
						aria-label={`${feature.key} merged`}
						className="progress progress-success mt-2 w-full"
						max={bar.max}
						value={bar.value}
					/>
				)}
				<div className="mt-2 flex min-h-12 flex-col gap-2">
					{!tasksArrived ? (
						<output
							aria-label="Reading the tasks"
							className="min-h-10 rounded-lg bg-base-200/50 block"
						/>
					) : mine.length === 0 ? (
						<p className="text-xs opacity-60">No tasks match.</p>
					) : (
						mine.map((task) => (
							<TaskCard
								agents={agents}
								key={task.key}
								merge={merge}
								onAssign={onAssign}
								project={project}
								task={task}
							/>
						))
					)}
				</div>
			</details>
		</section>
	);
}

/** The features pane: every feature, collapsible, with its bar and its tasks. */
export function FeaturesPane({
	features,
	tasks,
	merge,
	progress,
	agents,
	ctx,
	project,
	refresh,
	onAssign,
	arrived,
	partErrors,
}: {
	readonly features: readonly Feature[];
	readonly tasks: readonly Task[];
	readonly merge: MergeList;
	readonly progress: Progress;
	readonly agents: readonly Agent[];
	readonly ctx: UIContext;
	readonly project: string;
	readonly refresh: () => Promise<void>;
	readonly onAssign: ((task: string, agent: string) => void) | undefined;
	readonly arrived?: Readonly<Partial<Record<string, boolean>>>;
	readonly partErrors?: Readonly<Partial<Record<string, string>>>;
}) {
	const featuresArrived = arrived?.features ?? true;
	const tasksArrived = arrived?.tasks ?? true;
	return (
		<Section
			id="features"
			onDragOver={(event) => {
				event.preventDefault();
			}}
			onDrop={(event) => {
				event.preventDefault();
				const what = carrying();
				// (Back onto the features pane means "out of its agent's queue" — and only for a
				// task that is on one: a suggestion, or a card released where it already is,
				// asks udl for nothing.)
				if (what === null || what.kind !== "task") {
					return;
				}
				const onAQueue = agents.some((agent) =>
					agent.queue.some((entry) => entry.key === what.key),
				);
				if (!onAQueue) {
					carry(null);
					return;
				}
				void drop(ctx, what, { kind: "features" }, project, refresh);
			}}
			page="board"
			title="Features"
		>
			{partErrors?.features !== undefined && (
				<p className="text-error text-xs">{partErrors.features}</p>
			)}
			{partErrors?.tasks !== undefined && <p className="text-error text-xs">{partErrors.tasks}</p>}
			{partErrors?.merge !== undefined && <p className="text-error text-xs">{partErrors.merge}</p>}
			{!featuresArrived ? (
				<output
					aria-label="Reading the features"
					className="min-h-24 rounded-xl bg-base-200/50 block"
				/>
			) : (
				features.map((feature) => (
					<FeatureBlock
						agents={agents}
						feature={feature}
						key={feature.key}
						merge={merge}
						onAssign={onAssign}
						progress={progress}
						project={project}
						progressArrived={arrived?.progress ?? true}
						tasks={tasks}
						tasksArrived={tasksArrived}
					/>
				))
			)}
		</Section>
	);
}
