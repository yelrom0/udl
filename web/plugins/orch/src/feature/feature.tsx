import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useState } from "react";
import { setCurrentAbout } from "../chatLink";
import type { Entry } from "../contents";
import { featureCrumbs } from "../crumbs";
import { useFeature, useLocatedProject, useReading } from "../hooks";
import { LocatedChoice } from "../located";
import { specHeadings } from "../markdown";
import { type ProgressCount, progressBar, progressWords } from "../model";
import { Page, Said } from "../page";
import { Comments, useCommentSource } from "../parts/comments";
import { Links } from "../parts/links";
import { SpecCard } from "../parts/spec";
import { RepoLink } from "../repoLink";
import { Contents, entryOf, Section, specEntry } from "../sections";
import { Tasks } from "./tasks";

/** A forecast's day, in the reader's own clock: udl gives an instant, the page gives a day. */
function dayOf(forecast: string): string {
	const when = new Date(forecast);
	return Number.isNaN(when.getTime())
		? forecast
		: when.toLocaleDateString(undefined, { day: "numeric", month: "short", year: "numeric" });
}

/** When what is left of the feature is likely done, in words (45.19), or null when there is
 * nothing to say: no tasks, nothing left, or no forecast could be read. */
function forecastLine(
	one: ProgressCount,
	forecast: string | null,
	progressAnswered: boolean,
): string | null {
	if (one.tasks === 0) {
		return null;
	}
	if (forecast !== null) {
		const likely = `likely ${dayOf(forecast)}`;
		if (one.unsized === 0) {
			return likely;
		}
		const many = one.unsized === 1 ? "task without a size is" : "tasks without a size are";
		return `${likely} · ${one.unsized} ${many} not in it`;
	}
	if (progressAnswered && one.points > one.merged) {
		return "No forecast: no agent works on it yet";
	}
	if (one.unsized > 0 && one.unsized === one.tasks) {
		return "No forecast: its tasks have no size yet";
	}
	return null;
}

/**
 * A feature (29.5): its spec, its tasks in order, its points and forecast, what points at it,
 * and its notes. The spec and the tasks are editable here — the feature is where work is
 * planned, so it is where a task is added or split.
 */
export const FeaturePage: Component<RouteProps> = ({ ctx, params, search }) => {
	const key = params.key ?? "";
	const [failedKey, setFailedKey] = useState("");
	const attempt = `feature:${key}:${(search.project ?? "").trim()}`;
	const failed = failedKey === attempt;
	const located = useLocatedProject(ctx, "feature", key, search, failed);
	const ready = located.loaded && !located.choosing;
	const { info, points, pulls, progressAnswered, error, code, refresh } = useFeature(
		ctx,
		key,
		located.project,
		ready,
	);
	useEffect(() => {
		if (error !== null && info === null && code === "does_not_exist") {
			setFailedKey(attempt);
		}
	}, [error, info, code, attempt]);
	const commentSource = useCommentSource(ctx, info?.feature?.project ?? "");
	const feature = info?.feature ?? null;
	// (Every write names the project: a feature's own answer says which one it is.)
	const project = feature?.project ?? "";
	const reading = useReading(info === null && error === null);
	// (The words and the bar are the feature's own totals; only the forecast is the project's
	// progress row.)
	const counts: ProgressCount | null =
		info === null
			? null
			: {
					tasks: info.totals.tasks,
					tasks_merged: info.totals.tasks_merged,
					unsized: info.totals.unsized,
					points: info.totals.points,
					merged: info.totals.points_merged,
				};
	const bar = counts === null ? null : progressBar(counts);
	const countsWords = counts === null ? null : progressWords(counts);
	const words = counts === null ? null : forecastLine(counts, points.forecast, progressAnswered);
	// (What the page is made of, in its order: a spec's own headings under the spec.)
	const page = `feature/${key}`;
	useEffect(() => {
		if (project === "" || key === "") return;
		setCurrentAbout(`feature:${project}:${key}`);
		return () => setCurrentAbout(null);
	}, [project, key]);
	const entries: readonly Entry[] = [
		specEntry(specHeadings(info?.spec ?? "")),
		entryOf("tasks", "Tasks"),
		entryOf("notes", "Comments"),
		entryOf("links", "Links"),
		entryOf("progress", "Progress"),
	];
	if (located.choosing) {
		return (
			<Page ctx={ctx} crumbs={featureCrumbs(key, null)} title={`Feature ${key}`}>
				<LocatedChoice ctx={ctx} kind="feature" matches={located.matches} />
			</Page>
		);
	}
	return (
		<Page ctx={ctx} crumbs={featureCrumbs(key, feature)} title={`Feature ${key}`}>
			{error !== null && <p className="text-error">{error}</p>}
			{reading && <Said>Reading the feature…</Said>}
			{feature !== null && <Contents entries={entries} page={page} />}
			{feature !== null && info !== null && (
				<div className="grid gap-4 lg:grid-cols-3">
					<div className="flex flex-col gap-4 lg:col-span-2">
						<div className="flex flex-wrap items-baseline gap-2">
							<h2 className="text-xl font-semibold">{feature.title}</h2>
							<RepoLink ctx={ctx} project={project} />
							<span className="badge badge-ghost badge-sm border-base-content/20">
								{feature.status}
							</span>
						</div>
						<SpecCard
							ctx={ctx}
							id="spec"
							page={page}
							project={project}
							onSave={async (spec) => {
								await ctx.call("orch_set_feature", { key, project, spec });
								await refresh();
							}}
							spec={info.spec}
							title="Spec"
						/>
						<Tasks
							id="tasks"
							page={page}
							onAdd={async (title) => {
								// (No key: udl takes the feature's next one.)
								await ctx.call("orch_set_task", { feature: key, project, title });
								await refresh();
							}}
							onSplit={async (task, into) => {
								await ctx.call("orch_split_task", {
									key: task,
									project,
									into: into.map((title) => ({ title })),
								});
								await refresh();
							}}
							pulls={pulls}
							tasks={info.tasks}
						/>
						<Comments
							ctx={ctx}
							id="notes"
							page={page}
							notes={info.notes}
							item={`feature:${project}:${key}`}
							project={project}
							spec={info?.spec ?? ""}
							onAdd={async (note) => {
								await ctx.call("orch_add_note", {
									owner_kind: "feature",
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
						<Section id="progress" page={page} title="Progress">
							{countsWords !== null && <p className="text-2xl font-semibold">{countsWords}</p>}
							{bar !== null && (
								<progress
									aria-label={`${key} merged`}
									className="progress progress-primary mt-2 h-1.5 w-full"
									max={bar.max}
									value={bar.value}
								/>
							)}
							{words !== null && <p className="text-xs opacity-70">{words}</p>}
						</Section>
						<Links
							id="links"
							page={page}
							links={info.links}
							onAdd={async (link) => {
								await ctx.call("orch_add_link", {
									owner_kind: "feature",
									owner: key,
									project,
									...link,
								});
								await refresh();
							}}
						/>
					</div>
				</div>
			)}
		</Page>
	);
};
