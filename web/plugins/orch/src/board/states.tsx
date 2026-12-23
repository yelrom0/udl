import type { UIContext } from "@udl/ui-sdk";
import { useState } from "react";
import type { components } from "../../../../packages/api/src/schema";
import { KeyLink } from "../keyLink";
import { LinkChip } from "../linkChip";
import { type Agent, isQuestionKey, type MergeList, POINTS, type Task } from "../model";
import { SizeChip } from "../sizeChip";
import { TagChips } from "../tagChip";
import { assigned, carry, carrying, drop, taskOf, type What } from "./drops";
import { AssignMenu, pageOf, pullOf } from "./features";

/** A task's state, from the generated schema: every one of them belongs in a column or in none. */
export type State = components["schemas"]["State"];

/** The six columns of the board by state (45.1), in reading order. */
export type ColumnId = "todo" | "in_progress" | "blocked" | "ready" | "merged" | "done";

/** One column: its id, its heading, and the states whose tasks it holds. */
export interface Column {
	readonly id: ColumnId;
	readonly title: string;
	readonly states: readonly State[];
}

/** Every state the generated State type names (for reading a URL's list of them). */
export const STATES: readonly State[] = [
	"open",
	"queued",
	"in_progress",
	"blocked",
	"ready",
	"merged",
	"done",
	"moved",
	"cancelled",
];

/** The six columns, in the order a person reads them: To do holds open and queued. */
export const COLUMNS: readonly Column[] = [
	{ id: "todo", title: "To do", states: ["open", "queued"] },
	{ id: "in_progress", title: "In progress", states: ["in_progress"] },
	{ id: "blocked", title: "Blocked", states: ["blocked"] },
	{ id: "ready", title: "Ready", states: ["ready"] },
	{ id: "merged", title: "Merged", states: ["merged"] },
	{ id: "done", title: "Done", states: ["done"] },
];

/** Whether `value` is one of the generated states. */
export function isState(value: string): value is State {
	return STATES.some((one) => one === value);
}

/** The column a state belongs in, or null when it has none (`moved`, `cancelled`). */
export function columnOf(state: string): ColumnId | null {
	switch (state) {
		case "open":
		case "queued":
			return "todo";
		case "in_progress":
			return "in_progress";
		case "blocked":
			return "blocked";
		case "ready":
			return "ready";
		case "merged":
			return "merged";
		case "done":
			return "done";
		default:
			return null;
	}
}

/** What a drop on a column asks udl for: To do asks for `open`, every other column for its state. */
export function targetStateOf(column: Column): State {
	return column.id === "todo" ? "open" : (column.states[0] ?? "open");
}

/** How many cards a column draws before its "Show more" button (45.1). */
const PAGE = 50;

/** How long a done task stays in the Done column before "Show older" (45.1). */
const DONE_DAYS = 14;
const DAY_MS = 24 * 60 * 60 * 1000;

/** A card moved, waiting for udl's answer and the board's next read. */
interface PendingMove {
	readonly to: ColumnId;
	readonly task: Task;
}

type Pending = Readonly<Record<string, PendingMove>>;
type Failures = Readonly<Record<string, string>>;

/** Whether a done task is inside the Done column's last 14 days. */
function recent(task: Task, now: number): boolean {
	const at = Date.parse(task.updated_at);
	return !Number.isNaN(at) && at >= now - DONE_DAYS * DAY_MS;
}

/** A queued task's agent and place in its queue, as one line. */
function queueLine(task: Task): string {
	const parts: string[] = [];
	if (task.assignee !== null && task.assignee !== "") {
		parts.push(task.assignee);
	}
	if (task.position !== null) {
		parts.push(`place ${task.position + 1}`);
	}
	return parts.join(" · ");
}

function countWords(count: number): string {
	return `${count} ${count === 1 ? "task" : "tasks"}`;
}

function pointWords(points: number): string {
	return `${points} ${points === 1 ? "point" : "points"}`;
}

/** The points a column's tasks come to: unsized tasks are worth none. */
function pointsOf(tasks: readonly Task[]): number {
	return tasks.reduce((sum, task) => sum + (task.size === null ? 0 : POINTS[task.size]), 0);
}

/** "Move to…": the keyboard's path to the same call a drop makes. */
function MoveMenu({
	current,
	onMove,
}: {
	readonly current: ColumnId;
	readonly onMove: (column: Column) => void;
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
				Move to…
			</button>
			{open && (
				<div
					className="menu menu-sm absolute right-0 z-10 rounded-box bg-base-100 shadow"
					role="menu"
				>
					{COLUMNS.filter((column) => column.id !== current).map((column) => (
						<button
							key={column.id}
							onClick={() => {
								setOpen(false);
								onMove(column);
							}}
							role="menuitem"
							type="button"
						>
							{column.title}
						</button>
					))}
				</div>
			)}
		</div>
	);
}

/** One task, in its state column: its key and title, its size, and what its column shows. */
function TaskCard({
	agents,
	column,
	failure,
	merge,
	onAssign,
	onMove,
	task,
}: {
	readonly agents: readonly Agent[];
	readonly column: ColumnId;
	readonly failure: string | undefined;
	readonly merge: MergeList;
	readonly onAssign: (agent: string) => void;
	readonly onMove: (column: Column) => void;
	readonly task: Task;
}) {
	const pull = column === "ready" ? pullOf(merge, task.key) : null;
	const queued = column === "todo" && task.state === "queued" ? queueLine(task) : "";
	return (
		<article
			aria-label={`${task.key} ${task.title}`}
			className="flex flex-col gap-1 rounded-lg border border-base-content/20 bg-base-100 p-2"
			data-task={task.key}
			draggable
			onDragEnd={() => {
				carry(null);
			}}
			onDragStart={() => {
				carry({
					kind: "task",
					key: task.key,
					state: task.state,
					assignee: task.assignee,
				});
			}}
		>
			<div className="flex flex-wrap items-center gap-2">
				<a className="link link-hover min-w-0 flex-1 truncate text-sm" href={pageOf(task.key)}>
					<span className="font-mono">{task.key}</span> {task.title}
				</a>
				<SizeChip size={task.size} />
				<TagChips tags={task.tags} />
				<span className="badge badge-sm badge-ghost">{task.state}</span>
			</div>
			{queued !== "" && <p className="text-xs opacity-70">{queued}</p>}
			{column === "blocked" && task.blocked_on !== null && (
				<p className="text-xs opacity-70">
					Waiting on{" "}
					{isQuestionKey(task.blocked_on) ? (
						<KeyLink kind="question" label={task.blocked_on} />
					) : (
						task.blocked_on
					)}
				</p>
			)}
			{column === "ready" && pull !== null && <LinkChip kind="pull" url={pull} />}
			<div className="flex items-center justify-end gap-1">
				<AssignMenu agents={agents} onAssign={onAssign} />
				<MoveMenu current={column} onMove={onMove} />
			</div>
			{failure !== undefined && (
				<p className="text-error text-xs" role="alert">
					{failure}
				</p>
			)}
		</article>
	);
}

/** One column: its count and points, its cards (50 at a time), and its fold. */
function ColumnView({
	agents,
	allTasks,
	column,
	tasks,
	merge,
	collapsed,
	failures,
	limit,
	showOlder,
	onAssign,
	onCollapse,
	onMove,
	onShowMore,
	onShowOlder,
}: {
	readonly agents: readonly Agent[];
	readonly allTasks: readonly Task[];
	readonly column: Column;
	readonly tasks: readonly Task[];
	readonly merge: MergeList;
	readonly collapsed: boolean;
	readonly failures: Failures;
	readonly limit: number;
	readonly showOlder: boolean;
	readonly onAssign: (task: Task, agent: string) => void;
	readonly onCollapse: () => void;
	readonly onMove: (task: Task, column: Column) => void;
	readonly onShowMore: () => void;
	readonly onShowOlder: () => void;
}) {
	const now = Date.now();
	const older = column.id === "done" && !showOlder ? tasks.filter((one) => !recent(one, now)) : [];
	const listed =
		column.id === "done" && !showOlder ? tasks.filter((one) => recent(one, now)) : tasks;
	const points = pointsOf(listed);
	const drawn = listed.slice(0, limit);
	return (
		<section
			aria-label={column.title}
			className="flex flex-col gap-2 rounded-xl border border-base-content/20 p-2"
			data-column={column.id}
			onDragOver={(event) => {
				event.preventDefault();
			}}
			onDrop={(event) => {
				event.preventDefault();
				const what = carrying();
				if (what === null) {
					return;
				}
				const key = taskOf(what);
				const task = allTasks.find((one) => one.key === key);
				if (task === undefined) {
					carry(null);
					return;
				}
				if (task.state === targetStateOf(column)) {
					carry(null);
					return;
				}
				onMove(task, column);
			}}
		>
			<header className="flex flex-col gap-1">
				<button
					aria-expanded={!collapsed}
					className="flex items-baseline gap-1 text-left text-sm font-semibold"
					onClick={onCollapse}
					type="button"
				>
					<span aria-hidden="true" className="text-xs opacity-70">
						{collapsed ? "▸" : "▾"}
					</span>
					{column.title}
				</button>
				<p className="text-xs opacity-70">{`${countWords(listed.length)} · ${pointWords(points)}`}</p>
			</header>
			{!collapsed && (
				<>
					{drawn.length === 0 ? (
						<p className="text-xs opacity-60">Nothing here.</p>
					) : (
						<div className="flex flex-col gap-2">
							{drawn.map((task) => (
								<TaskCard
									agents={agents}
									column={column.id}
									failure={failures[task.key]}
									key={task.key}
									merge={merge}
									onAssign={(agent) => {
										onAssign(task, agent);
									}}
									onMove={(target) => {
										onMove(task, target);
									}}
									task={task}
								/>
							))}
						</div>
					)}
					{listed.length > limit && (
						<button className="btn btn-ghost btn-xs" onClick={onShowMore} type="button">
							Show more
						</button>
					)}
					{column.id === "done" && older.length > 0 && (
						<button className="btn btn-ghost btn-xs" onClick={onShowOlder} type="button">
							Show older
						</button>
					)}
				</>
			)}
		</section>
	);
}

/**
 * The board by state (45.1): one column per column of the Concepts table, each with its count
 * and points, drag or "Move to…" through the same function, and an optimistic move cleared only
 * after the board has been read again.
 */
export function StateBoard({
	agents = [],
	ctx,
	failures: givenFailures,
	merge,
	pending: givenPending,
	project,
	refresh,
	tasks,
}: {
	readonly agents?: readonly Agent[] | undefined;
	readonly ctx: UIContext;
	readonly failures?: Failures | undefined;
	readonly merge: MergeList;
	readonly pending?: Pending | undefined;
	readonly project: string;
	readonly refresh: () => Promise<void>;
	readonly tasks: readonly Task[];
}) {
	const [pending, setPending] = useState<Pending>(givenPending ?? {});
	const [failures, setFailures] = useState<Failures>(givenFailures ?? {});
	const [collapsed, setCollapsed] = useState<readonly ColumnId[]>([]);
	const [limits, setLimits] = useState<Readonly<Record<ColumnId, number>>>(() => ({
		todo: PAGE,
		in_progress: PAGE,
		blocked: PAGE,
		ready: PAGE,
		merged: PAGE,
		done: PAGE,
	}));
	const [showOlder, setShowOlder] = useState(false);
	const [selected, setSelected] = useState<ColumnId>("todo");

	const tasksIn = (id: ColumnId): Task[] => {
		const found = tasks.filter(
			(task) => columnOf(task.state) === id && pending[task.key] === undefined,
		);
		for (const move of Object.values(pending)) {
			if (move.to === id) {
				found.push(move.task);
			}
		}
		return found;
	};

	const moveTask = async (task: Task, column: Column): Promise<void> => {
		const target = targetStateOf(column);
		if (task.state === target || pending[task.key] !== undefined) {
			return;
		}
		setFailures((old) => {
			if (!(task.key in old)) {
				return old;
			}
			const next = { ...old };
			delete next[task.key];
			return next;
		});
		const what: What = {
			kind: "task",
			key: task.key,
			state: task.state,
			assignee: task.assignee,
		};
		setPending((old) => ({
			...old,
			[task.key]: { to: column.id, task: { ...task, state: target } },
		}));
		const result = await drop(ctx, what, { kind: "state", state: target }, project, refresh);
		// (Pending is dropped only now, after `drop` has read the board again: the card never
		// jumps back for a moment between udl's answer and the read.)
		setPending((old) => {
			if (!(task.key in old)) {
				return old;
			}
			const next = { ...old };
			delete next[task.key];
			return next;
		});
		if (result.refused && result.reason !== null) {
			setFailures((old) => ({ ...old, [task.key]: result.reason ?? "" }));
		}
	};

	return (
		<div className="flex flex-col gap-2">
			<label className="flex flex-col gap-1 text-xs md:hidden">
				Column
				<select
					aria-label="Column"
					className="select select-sm select-bordered"
					onChange={(event) => {
						const found = COLUMNS.find((one) => one.id === event.target.value);
						if (found !== undefined) {
							setSelected(found.id);
						}
					}}
					value={selected}
				>
					{COLUMNS.map((column) => (
						<option key={column.id} value={column.id}>
							{column.title}
						</option>
					))}
				</select>
			</label>
			<div className="grid gap-3 md:grid-cols-2 lg:grid-cols-3 xl:grid-cols-6">
				{COLUMNS.map((column) => {
					const isCollapsed = collapsed.includes(column.id);
					return (
						<div
							className={`${selected === column.id ? "flex" : "hidden md:flex"} min-w-0 flex-col ${
								isCollapsed ? "md:max-w-16" : ""
							}`}
							key={column.id}
						>
							<ColumnView
								agents={agents}
								allTasks={tasks}
								collapsed={isCollapsed}
								column={column}
								failures={failures}
								limit={limits[column.id]}
								merge={merge}
								onAssign={(task, agent) => {
									void assigned(ctx, task.key, agent, project, refresh);
								}}
								onCollapse={() => {
									setCollapsed((old) =>
										old.includes(column.id)
											? old.filter((one) => one !== column.id)
											: [...old, column.id],
									);
								}}
								onMove={(task, target) => {
									void moveTask(task, target);
								}}
								onShowMore={() => {
									setLimits((old) => ({ ...old, [column.id]: old[column.id] + PAGE }));
								}}
								onShowOlder={() => {
									setShowOlder(true);
								}}
								showOlder={showOlder}
								tasks={tasksIn(column.id)}
							/>
						</div>
					);
				})}
			</div>
		</div>
	);
}
