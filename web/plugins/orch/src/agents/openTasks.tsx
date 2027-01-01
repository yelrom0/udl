import { useNow } from "../inbox/now";
import type { OpenTask } from "../model";
import { projectQuery } from "../stores/project";
import { workspaceHref } from "../workspace";

/** How long something has been so, in words: `4 min`, `2 h`, `1 d`. */
export function elapsedWords(since: string | null, now: number): string {
	if (since === null) {
		return "";
	}
	const at = Date.parse(since);
	if (Number.isNaN(at)) {
		return "";
	}
	const minutes = Math.max(0, Math.round((now - at) / 60_000));
	if (minutes < 60) {
		return `${minutes} min`;
	}
	const hours = Math.floor(minutes / 60);
	if (hours < 24) {
		return `${hours} h`;
	}
	return `${Math.floor(hours / 24)} d`;
}

/** What an open task waits for, in words, with how long it has waited (63.5). */
export function waitWords(task: OpenTask, now: number): string {
	const elapsed = elapsedWords(task.since, now);
	const withTime = (words: string): string => (elapsed === "" ? words : `${words}, ${elapsed}`);
	if (task.state === "working") {
		return "working";
	}
	if (task.state === "idle") {
		return "not running";
	}
	if (task.state === "set_aside") {
		return withTime("set aside");
	}
	switch (task.waits_for) {
		case "tests":
			return withTime("local tests");
		case "ci":
			return withTime("GitHub's checks");
		case "bot":
			return withTime("the review");
		case "manager":
			return withTime("its manager");
		case "answer":
			return withTime("an answer");
		case "limit":
			return withTime("its quota");
		default:
			return withTime("waiting");
	}
}

/** Where a task's own page is, in its project. */
function pageOf({ project, key }: Pick<OpenTask, "project" | "key">): string {
	return `${workspaceHref(`/ui/p/orch/tasks/${encodeURIComponent(key)}`)}${projectQuery(project)}`;
}

/** Where a gate job's output is read: its task's Tests section (63.5). */
export function gateHref(task: Pick<OpenTask, "project" | "key">): string {
	return `${pageOf(task)}#tests`;
}

/** One open task's line: its key, what it waits for in words, and its job and pull (63.5). */
export function OpenTaskLine({ task, now }: { readonly task: OpenTask; readonly now: number }) {
	return (
		<li className="flex flex-wrap items-center gap-2 text-xs">
			<a className="link link-hover font-mono" href={pageOf(task)}>
				{task.key}
			</a>
			<span className="min-w-0 max-w-56 truncate opacity-70">{task.title}</span>
			<span>{waitWords(task, now)}</span>
			{task.stacked_on !== null && (
				<span className="opacity-60">{`stacked on ${task.stacked_on}`}</span>
			)}
			{task.job !== null && (
				<a className="link link-hover" href={gateHref(task)}>
					job output
				</a>
			)}
			{task.pull !== null && (
				<a className="link link-hover" href={task.pull} rel="noreferrer" target="_blank">
					pull
				</a>
			)}
		</li>
	);
}

/** An agent's open tasks, each with what it waits for (63.5). */
export function OpenTasks({
	label,
	tasks,
}: {
	readonly label: string;
	readonly tasks: readonly OpenTask[];
}) {
	const now = useNow();
	if (tasks.length === 0) {
		return null;
	}
	return (
		<ul aria-label={label} className="flex flex-col gap-1">
			{tasks.map((task) => (
				<OpenTaskLine key={`${task.project}/${task.key}`} now={now} task={task} />
			))}
		</ul>
	);
}
