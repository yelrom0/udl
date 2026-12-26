import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect } from "react";
import { setCurrentAbout } from "../chatLink";
import type { Entry } from "../contents";
import { taskCrumbs } from "../crumbs";
import { useReading, useTask } from "../hooks";
import { KeyLink } from "../keyLink";
import { specHeadings } from "../markdown";
import { durationOf, isQuestionKey } from "../model";
import { Page, Said } from "../page";
import { Comments, useCommentSource } from "../parts/comments";
import { Links } from "../parts/links";
import { SpecCard } from "../parts/spec";
import { wrote } from "../parts/writing";
import { Contents, entryOf, Section, specEntry } from "../sections";
import { SizeChip } from "../sizeChip";
import { TagChips } from "../tagChip";
import { workspaceHref } from "../workspace";
import { Keys, PullCard, SessionLine, StateBox } from "./parts";
import { TestsHere } from "./tests";

/**
 * A task (29.5): where it sits (a breadcrumb back to its feature), its spec, its state and the
 * moves a person may make, who holds it, what it needs and what it unblocks, its pull and
 * whether that may merge, what it is expected to take and has taken, every link, its notes as a
 * timeline, its questions and its session.
 */
export const TaskPage: Component<RouteProps> = ({ ctx, params }) => {
	const key = params.key ?? "";
	const { info, estimate, readiness, session, agents, error, refresh } = useTask(ctx, key);
	const commentSource = useCommentSource(ctx, info?.feature?.project ?? "");
	const task = info?.task ?? null;
	// (Every write names the project: the task's feature says which one it is.)
	const project = info?.feature?.project ?? "";
	const reading = useReading(info === null && error === null);
	// (What the page is made of, in its order: a spec's own headings under the spec.)
	const page = `task/${key}`;
	useEffect(() => {
		if (project === "" || key === "") return;
		setCurrentAbout(`task:${project}:${key}`);
		return () => setCurrentAbout(null);
	}, [project, key]);
	const entries: readonly Entry[] = [
		specEntry(specHeadings(task?.spec ?? "")),
		entryOf("notes", "Comments"),
		entryOf("state", "State"),
		entryOf("assignee", "Assignee"),
		entryOf("needs", "Needs"),
		entryOf("unblocks", "Unblocks"),
		entryOf("pull", "Pull"),
		entryOf("tests", "Tests here"),
		entryOf("links", "Links"),
		entryOf("questions", "Questions"),
		entryOf("session", "Session"),
	];
	return (
		<Page
			ctx={ctx}
			crumbs={taskCrumbs(key, task?.title ?? null, info?.feature ?? null)}
			title={`Task ${key}`}
		>
			{error !== null && <p className="text-error">{error}</p>}
			{reading && <Said>Reading the task…</Said>}
			{task !== null && <Contents entries={entries} page={page} />}
			{task !== null && info !== null && (
				<>
					<div className="flex flex-wrap items-baseline gap-2">
						<h2 className="text-xl font-semibold">{task.title}</h2>
						<SizeChip size={task.size} />
						<TagChips tags={task.tags} />
						{estimate !== null && estimate.estimate !== null && (
							<span className="text-xs opacity-70">{`${durationOf(estimate.estimate)} expected`}</span>
						)}
						{estimate !== null && estimate.worked !== "" && (
							<span className="text-xs opacity-70">{`${durationOf(estimate.worked)} worked`}</span>
						)}
					</div>
					<div className="grid gap-4 lg:grid-cols-3">
						<div className="flex flex-col gap-4 lg:col-span-2">
							<SpecCard
								id="spec"
								page={page}
								onSave={async (spec) => {
									await ctx.call("orch_set_task", { key, project, spec });
									await refresh();
								}}
								spec={task.spec}
								title="Spec"
							/>
							<Comments
								ctx={ctx}
								id="notes"
								page={page}
								notes={info.notes}
								item={`task:${project}:${key}`}
								project={project}
								spec={task.spec}
								onAdd={async (note) => {
									await ctx.call("orch_add_note", {
										owner_kind: "task",
										owner: key,
										project,
										...note,
									});
									await refresh();
								}}
								onRetryMention={async (run) => {
									await ctx.call("orch_retry_mention", { run });
									await refresh();
								}}
								onStopMention={async (run) => {
									await ctx.call("orch_stop_mention", { run });
									await refresh();
								}}
								source={commentSource}
							/>
						</div>
						<div className="flex flex-col gap-4">
							<StateBox
								id="state"
								page={page}
								onMove={(to) =>
									wrote(
										ctx,
										async () => {
											await ctx.call("orch_move_task", { key, project, to });
										},
										refresh,
									)
								}
								state={task.state}
							/>
							<Section id="assignee" page={page} title="Assignee">
								{task.assignee === null ? (
									<p className="text-sm opacity-70">Nobody.</p>
								) : agents.includes(task.assignee) ? (
									<a
										className="link link-hover text-sm"
										href={workspaceHref(`/ui/p/orch/agents/${encodeURIComponent(task.assignee)}`)}
									>
										{task.assignee}
									</a>
								) : (
									// (A person, `user:<name>`, or an agent udl no longer has: no page to go to.)
									<span className="text-sm">{task.assignee}</span>
								)}
								{task.blocked_on !== null && (
									<section
										aria-label="Waiting on"
										className="flex items-center gap-1 text-xs opacity-70"
									>
										Waiting on{" "}
										{isQuestionKey(task.blocked_on) ? (
											// (A question is a page to go to; a line of text is not.)
											<KeyLink kind="question" label={task.blocked_on} />
										) : (
											task.blocked_on
										)}
									</section>
								)}
								{task.hold !== null && <p className="text-xs opacity-70">{`Held: ${task.hold}`}</p>}
								{task.branch !== "" && (
									<p className="font-mono text-xs opacity-70">{task.branch}</p>
								)}
							</Section>
							<Keys
								empty="Nothing: it waits on no other task."
								id="needs"
								page={page}
								keys={task.needs}
								kind="task"
								name="Needs"
							/>
							<Keys
								empty="Nothing waits on it."
								id="unblocks"
								page={page}
								keys={info.unblocks}
								kind="task"
								name="Unblocks"
							/>
							<PullCard id="pull" links={info.links} page={page} readiness={readiness} />
							<Section id="tests" page={page} title="Tests here">
								<TestsHere ctx={ctx} project={project} repo={task.repo ?? ""} task={key} />
							</Section>
							<Links
								id="links"
								page={page}
								links={info.links}
								onAdd={async (link) => {
									await ctx.call("orch_add_link", {
										owner_kind: "task",
										owner: key,
										project,
										...link,
									});
									await refresh();
								}}
							/>
							<Keys
								empty="No questions about it."
								id="questions"
								page={page}
								keys={info.questions.map((question) => question.key)}
								kind="question"
								name="Questions"
							/>
							<SessionLine page={page} session={session} />
						</div>
					</div>
				</>
			)}
		</Page>
	);
};
