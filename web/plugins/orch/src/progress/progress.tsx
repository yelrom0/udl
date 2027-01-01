import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useRef, useState } from "react";
import { BOARD, filterPath } from "../board/filters";
import { pageCrumbs } from "../crumbs";
import { usePageProject, useProgress, useReading } from "../hooks";
import { KeyLink } from "../keyLink";
import {
	asSize,
	type DayProgress,
	dayProgressOf,
	type FeatureProgress,
	type ModelRow,
	progressBar,
	progressWords,
	type RecentTask,
	STATES,
	type TaskCounts,
} from "../model";
import { ModelLink } from "../modelLink";
import { Page, Said } from "../page";
import { SizeChip } from "../sizeChip";
import { hasProjectChoice } from "../stores/project";
import { workspaceHref } from "../workspace";
import { BurnUp, type BurnUpSeries, dayLabel, longDayLabel, numbersAt } from "./burnUp";

/** The page's own route, which its project and day are written onto (`ctx.navigate`'s path of
 * the page's: the shell puts its own base in front of it). */
export const PROGRESS = "/p/orch/progress";

/** The ranges a person may ask the burn-up for (45.5). */
const RANGES: readonly { readonly value: string; readonly label: string }[] = [
	{ value: "2w", label: "Last 2 weeks" },
	{ value: "6w", label: "Last 6 weeks" },
	{ value: "all", label: "All time" },
];

/** The series the chart may draw, and their toggles (45.5). */
const SERIES: readonly { readonly key: BurnUpSeries; readonly label: string }[] = [
	{ key: "merged", label: "Merged" },
	{ key: "scope", label: "Scope" },
	{ key: "forecast", label: "Forecast" },
];

/** The series shown when the URL names none. */
const DEFAULT_SERIES = SERIES.map((one) => one.key).join(",");

/** A card with a clear edge (DESIGN.md's rule: a base-content 20 % border and a shadow). */
const CARD = "card border border-base-content/20 bg-base-100 shadow-sm";

/** A duration, in hours (`PT4H24M` is `4.4`). */
function hoursOf(duration: string): number {
	const match = /^P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?$/.exec(duration);
	if (match === null) {
		return 0;
	}
	const [, days, hours, minutes, seconds] = match;
	return (
		Number(days ?? 0) * 24 +
		Number(hours ?? 0) +
		Number(minutes ?? 0) / 60 +
		Number(seconds ?? 0) / 3600
	);
}

/** Hours, the way the page writes them (`4.4 h`). */
function hours(hours: number): string {
	return `${hours.toFixed(1)} h`;
}

/** A ratio, the way the page writes it (`1.16×`). */
function times(ratio: number): string {
	return `${ratio.toFixed(2)}×`;
}

/** What a ratio's colour says: amber when the work ran over, green when it came in under. */
function ratioClass(ratio: number): string {
	if (ratio > 1.25) {
		return "text-warning font-semibold";
	}
	return ratio < 0.9 ? "text-success font-semibold" : "";
}

/** The page's path with the project, the range or the series changed: a cleared one leaves the
 * query. */
function progressPath(
	current: { readonly project: string; readonly range: string; readonly series: string },
	change: { readonly project?: string; readonly range?: string; readonly series?: string },
): string {
	const next = { ...current, ...change };
	const query = new URLSearchParams();
	for (const [key, value] of Object.entries(next)) {
		if (value !== "" && (key !== "project" || hasProjectChoice())) {
			query.set(key, value);
		}
	}
	const written = query.toString().replaceAll("%2C", ",");
	return written === "" ? PROGRESS : `${PROGRESS}?${written}`;
}

/** One of the four numbers at the top: what it is, the number, and what it is made of. */
function Stat({
	label,
	value,
	note,
	children,
}: {
	readonly label: string;
	readonly value: string;
	readonly note: string;
	readonly children?: React.ReactNode;
}) {
	return (
		<fieldset className={`${CARD} p-4`}>
			<legend className="px-1 text-xs uppercase tracking-wide opacity-60">{label}</legend>
			<p className="text-3xl font-semibold">{value}</p>
			<p className="text-xs opacity-70">{note}</p>
			{children}
		</fieldset>
	);
}

/** A card with its title and what sits beside it on the right. */
function Card({
	name,
	title,
	aside,
	children,
}: {
	readonly name: string;
	readonly title: string;
	readonly aside?: string;
	readonly children: React.ReactNode;
}) {
	return (
		<section aria-label={name} className={CARD}>
			<div className="card-body gap-3 p-4">
				<header className="flex flex-wrap items-baseline gap-2">
					<h2 className="card-title text-sm uppercase tracking-wide">{title}</h2>
					{aside !== undefined && <span className="ml-auto text-xs opacity-60">{aside}</span>}
				</header>
				{children}
			</div>
		</section>
	);
}

/** A state's badge classes, as the board and the rest of udl draw them (DESIGN.md). */
const STATE_BADGE: Readonly<Record<string, string>> = {
	open: "badge-ghost",
	queued: "badge-neutral badge-outline",
	in_progress: "badge-info",
	blocked: "badge-error",
	ready: "badge-success",
	merged: "badge-primary",
	done: "badge-success badge-outline",
	moved: "badge-warning badge-outline",
	cancelled: "badge-ghost",
};

/** The Tasks card (45.24): how many tasks the project has, and each state's share. */
function TasksCard({ project, tasks }: { readonly project: string; readonly tasks: TaskCounts }) {
	const merged = tasks.by_state.merged ?? 0;
	const done = tasks.by_state.done ?? 0;
	const cancelled = tasks.by_state.cancelled ?? 0;
	const counted = Math.max(0, tasks.total - cancelled);
	const shown = STATES.filter((state) => (tasks.by_state[state] ?? 0) > 0);
	const search = hasProjectChoice() && project !== "" ? { project } : {};
	return (
		<Card name="Tasks" title="Tasks">
			<p className="text-3xl font-semibold">
				{tasks.total === 1 ? "1 task" : `${tasks.total} tasks`}
			</p>
			<p className="text-xs opacity-70">{`${merged + done} of ${counted} done`}</p>
			{shown.length > 0 && (
				<ul className="flex flex-col gap-1 text-sm">
					{shown.map((state) => {
						const label = state.replace("_", " ");
						const href = workspaceHref(`/ui${filterPath(BOARD, search, { state })}`);
						return (
							<li key={state}>
								<a className="link link-hover flex flex-wrap items-center gap-2" href={href}>
									<span
										className={`badge badge-sm ${STATE_BADGE[state] ?? "badge-ghost"}${state === "cancelled" ? " line-through" : ""}`}
									>
										{label}
									</span>
									<span className="ml-auto tabular-nums">{tasks.by_state[state]}</span>
								</a>
							</li>
						);
					})}
				</ul>
			)}
		</Card>
	);
}

/** A feature's bar (45.19): by points when every task has a size, else by tasks. */
function FeatureRow({
	feature,
	project,
}: {
	readonly feature: FeatureProgress;
	readonly project: string;
}) {
	const bar = progressBar(feature);
	const words = progressWords(feature);
	const done =
		feature.tasks !== null
			? feature.tasks > 0 && feature.tasks_merged >= feature.tasks
			: feature.points > 0 && feature.merged >= feature.points;
	return (
		<li className="flex flex-col gap-1">
			<div className="flex items-baseline gap-2 text-sm">
				<KeyLink kind="feature" label={feature.key} project={project} title={feature.title} />
				{words !== null && <span className="ml-auto text-xs opacity-70">{words}</span>}
				{done ? (
					<span className="badge badge-success badge-sm">done</span>
				) : (
					feature.forecast !== null && (
						<span className="badge badge-ghost badge-sm">
							{longDayLabel(new Date(feature.forecast.likely))}
						</span>
					)
				)}
			</div>
			{bar !== null && (
				<progress
					className="progress progress-primary h-1.5"
					max={bar.max}
					value={bar.value}
					aria-label={`${feature.key}: ${feature.unsized > 0 ? "tasks merged" : "points merged"}`}
				/>
			)}
		</li>
	);
}

/** One merged task: what it was estimated at, what it took, and how far off that was. */
function RecentRow({ task, project }: { readonly task: RecentTask; readonly project: string }) {
	const estimated = hoursOf(task.estimate);
	const actual = hoursOf(task.actual);
	const ratio = estimated === 0 ? null : actual / estimated;
	return (
		<tr>
			<td className="w-full">
				<KeyLink kind="task" label={task.key} project={project} title={task.title} />
			</td>
			<td className="whitespace-nowrap">
				<SizeChip size={asSize(task.size)} />
			</td>
			<td className="whitespace-nowrap text-right tabular-nums">{hours(estimated)}</td>
			<td className="whitespace-nowrap text-right tabular-nums">{hours(actual)}</td>
			<td
				className={`whitespace-nowrap text-right tabular-nums ${ratio === null ? "" : ratioClass(ratio)}`}
			>
				{ratio === null ? "–" : times(ratio)}
			</td>
		</tr>
	);
}

/** One model's learned hours: what a point costs it, and what each size came to. */
function ModelRowView({ row }: { readonly row: ModelRow }) {
	return (
		<tr>
			<td>
				<p className="font-mono text-sm">
					<ModelLink model={row.model} />
				</p>
				<p className="text-xs opacity-60">{`${row.runner} · ${row.tasks} tasks`}</p>
			</td>
			<td className="whitespace-nowrap text-right tabular-nums">
				{row.hours_per_point.toFixed(1)}
			</td>
			{["S", "M", "L", "XL"].map((size) => (
				<td className="hidden whitespace-nowrap text-right tabular-nums sm:table-cell" key={size}>
					{row.hours_per_size[size] === undefined ? "–" : row.hours_per_size[size].toFixed(1)}
				</td>
			))}
		</tr>
	);
}

/**
 * The progress page (29.11, 45.5): the points merged of all of them, when the rest is forecast
 * to land and how sure that is, the burn-up itself, each feature's share and forecast, the tasks
 * merged lately against what they were estimated at, and what a point has cost each model.
 *
 * The project, the range and the series drawn are in the URL, so a view is a page someone can
 * send. A page opened without them is the only project, the last six weeks, and all three
 * series. A day's list and the table are read from the same series and opened in place.
 */
export const ProgressPage: Component<RouteProps> = ({ ctx, search }) => {
	const page = usePageProject(ctx, "progress", search, true);
	const project = page.project;
	const askedRange = search.range ?? "6w";
	const range = RANGES.some((one) => one.value === askedRange) ? askedRange : "6w";
	const seriesParam = search.series ?? DEFAULT_SERIES;
	const askedSeries = SERIES.filter((one) => seriesParam.split(",").includes(one.key)).map(
		(one) => one.key,
	);
	const shownSeries = askedSeries.length > 0 ? askedSeries : SERIES.map((one) => one.key);
	const ready = page.loaded && page.error === null;
	const { report, loaded, error } = useProgress(ctx, project, range, ready);
	const now = new Date();
	const [asTable, setAsTable] = useState(false);
	const [day, setDay] = useState<DayProgress | null>(null);
	const [cursorDay, setCursorDay] = useState<string | null>(null);
	const [dayError, setDayError] = useState<{
		readonly day: string;
		readonly message: string;
	} | null>(null);
	const dayRequest = useRef(0);
	const activeProject = project !== "" ? project : (report?.project ?? "");
	useEffect(() => {
		void activeProject;
		void range;
		dayRequest.current += 1;
		setDay(null);
		setDayError(null);
		setCursorDay(null);
	}, [activeProject, range]);
	const openDay = (chosen: string): void => {
		const wanted = report?.project ?? "";
		if (wanted === "") {
			return;
		}
		const todayDay = report?.series.at(-1)?.day ?? "";
		if (todayDay !== "" && chosen > todayDay) {
			return;
		}
		const request = ++dayRequest.current;
		setDayError(null);
		void ctx
			.call("orch_progress_day", { project: wanted, day: chosen })
			.then((answer) => {
				if (request !== dayRequest.current) {
					return;
				}
				setDay(dayProgressOf(answer));
			})
			.catch((reason: unknown) => {
				if (request !== dayRequest.current) {
					return;
				}
				setDay(null);
				setDayError({
					day: chosen,
					message: reason instanceof Error ? reason.message : String(reason),
				});
			});
	};
	// (What the pickers show and what a change carries: the project the page is of — the one it
	// was opened with, or the one udl took for an empty URL — the range, and the series drawn.)
	const shown = {
		project: project !== "" ? project : (report?.project ?? ""),
		range,
		series: shownSeries.join(","),
	};
	const shownError = page.error ?? error;
	const shownLoaded = page.loaded && (page.error !== null || loaded);
	const merged = report?.merged ?? 0;
	const scope = report?.points ?? 0;
	// (What was merged before the series' first day: a window cannot hold it, and the line that
	// starts at nothing would say the work began when the window did.)
	const mergedBefore = Math.max(
		0,
		merged - (report?.series ?? []).reduce((total, one) => total + one.merged, 0),
	);
	const forecast = report?.forecast;
	const todayDay = report?.series.at(-1)?.day ?? "";
	const shownDay = cursorDay ?? report?.series.at(-1)?.day ?? null;
	const futureDay =
		cursorDay !== null && shownDay !== null && todayDay !== "" && shownDay > todayDay;
	const numbers =
		report === null || report === undefined || forecast === undefined
			? null
			: numbersAt(report, mergedBefore, shownDay);
	const mergedShown = numbers?.total ?? merged;
	const scopeShown = numbers?.scope ?? scope;
	const left = numbers?.left ?? Math.max(0, scope - merged);
	const shareShown = numbers?.share ?? (scope === 0 ? 0 : Math.round((merged / scope) * 100));
	const paceShown = numbers?.pace ?? report?.pace ?? 0;
	const chosenLabel = shownDay === null ? "" : longDayLabel(new Date(`${shownDay}T00:00:00Z`));
	const spread =
		forecast === undefined || forecast === null || forecast.late === "" || forecast.early === ""
			? 0
			: Math.round(
					Math.abs(Date.parse(forecast.late) - Date.parse(forecast.early)) / 2 / 86_400_000,
				);
	const reading = useReading(!shownLoaded && shownError === null);
	return (
		<Page ctx={ctx} crumbs={pageCrumbs("Progress")} title="Progress">
			<div className="flex flex-wrap items-end justify-between gap-2">
				<Said>
					Points merged over time, and when the rest should land, learned from how long each size of
					task really took.
				</Said>
				<div className="flex flex-wrap items-end gap-2">
					<label className="flex flex-col gap-1 text-xs">
						Range
						<select
							aria-label="Range"
							className="select select-sm select-bordered"
							onChange={(event) => {
								ctx.navigate?.(progressPath(shown, { range: event.target.value }));
							}}
							value={range}
						>
							{RANGES.map((choice) => (
								<option key={choice.value} value={choice.value}>
									{choice.label}
								</option>
							))}
						</select>
					</label>
					<div className="flex flex-wrap items-center gap-3 text-xs">
						{SERIES.map((one) => (
							<label className="flex items-center gap-1" key={one.key}>
								<input
									aria-label={one.label}
									checked={shownSeries.includes(one.key)}
									className="checkbox checkbox-xs"
									disabled={shownSeries.length === 1 && shownSeries.includes(one.key)}
									onChange={(event) => {
										if (!event.target.checked && shownSeries.length === 1) {
											return;
										}
										const next = SERIES.filter((choice) =>
											choice.key === one.key
												? event.target.checked
												: shownSeries.includes(choice.key),
										).map((choice) => choice.key);
										ctx.navigate?.(progressPath(shown, { series: next.join(",") }));
									}}
									type="checkbox"
								/>
								{one.label}
							</label>
						))}
					</div>
					<button
						className="btn btn-sm"
						onClick={() => {
							setAsTable(!asTable);
							setCursorDay(null);
						}}
						type="button"
					>
						{asTable ? "Show as a chart" : "Show as a table"}
					</button>
				</div>
			</div>
			{shownError !== null && <p className="text-error">{shownError}</p>}
			{reading && <Said>Reading the progress…</Said>}
			{shownLoaded && shownError === null && report === null && (
				<Said>No project yet, so there is nothing to measure.</Said>
			)}
			{shownLoaded && shownError === null && report !== null && forecast !== undefined && (
				<>
					<div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
						<Stat
							label={
								cursorDay === null
									? "Merged"
									: futureDay
										? `Expected by ${chosenLabel}`
										: `Merged by ${chosenLabel}`
							}
							note={`of ${Math.round(scopeShown)} points · ${shareShown} %`}
							value={`${Math.round(mergedShown)}`}
						>
							<progress
								aria-label="Points merged"
								className={`progress mt-2 h-1.5 progress-primary${futureDay ? " opacity-50" : ""}`}
								max={Math.max(scopeShown, 1)}
								value={mergedShown}
							/>
						</Stat>
						<Stat
							label="Forecast"
							note={
								forecast === null
									? `no forecast yet · ${Math.round(left)} points left`
									: `±${spread} days${cursorDay === null ? "" : " from today"} · ${Math.round(left)} points left${cursorDay === null ? "" : ` on ${chosenLabel}`}`
							}
							value={
								forecast === null || forecast.likely === ""
									? "–"
									: longDayLabel(new Date(forecast.likely))
							}
						/>
						<Stat
							label="Pace"
							note={
								cursorDay === null
									? "points merged a day, over the last 7"
									: `points merged a day, over the 7 days up to ${chosenLabel}`
							}
							value={
								numbers?.pace === null
									? "–"
									: `${Number.isInteger(paceShown) ? paceShown : paceShown.toFixed(1)} pts/day`
							}
						/>
						<Stat
							label="Estimates"
							note="actual ÷ estimate, last 20"
							value={times(report.estimate_ratio)}
						/>
					</div>
					<div className="grid gap-4 xl:grid-cols-3">
						<div className="flex min-w-0 flex-col gap-4 xl:col-span-2">
							<Card aside={`project ${report.project}`} name="Burn-up" title="Burn-up">
								{asTable ? (
									<div className="overflow-x-auto">
										<table aria-label="The burn-up as a table" className="table table-sm">
											<thead>
												<tr className="text-xs uppercase opacity-60">
													<th>Day</th>
													<th className="text-right">Merged</th>
													<th className="text-right">Total</th>
													<th className="text-right">Scope</th>
												</tr>
											</thead>
											<tbody>
												{report.series.map((one) => {
													const total = numbersAt(report, mergedBefore, one.day).total;
													return (
														<tr key={one.day}>
															<td>{longDayLabel(new Date(`${one.day}T00:00:00Z`))}</td>
															<td className="whitespace-nowrap text-right tabular-nums">
																{one.merged}
															</td>
															<td className="whitespace-nowrap text-right tabular-nums">{total}</td>
															<td className="whitespace-nowrap text-right tabular-nums">
																{one.points}
															</td>
														</tr>
													);
												})}
											</tbody>
										</table>
									</div>
								) : (
									<BurnUp
										baseline={mergedBefore}
										day={cursorDay}
										forecast={report.forecast}
										numbers={numbers ?? undefined}
										onDay={setCursorDay}
										onOpenDay={openDay}
										series={report.series}
										today={now}
										visible={shownSeries}
									/>
								)}
								{(day !== null || dayError !== null) && (
									<section
										aria-label={`Merged on ${dayLabel(new Date(`${day?.day ?? dayError?.day ?? ""}T00:00:00Z`))}`}
										className="border-t border-base-content/10 pt-3"
									>
										<h3 className="text-sm font-semibold">
											{`Merged on ${longDayLabel(new Date(`${day?.day ?? dayError?.day ?? ""}T00:00:00Z`))}`}
										</h3>
										{dayError !== null ? (
											<p className="text-error">{dayError.message}</p>
										) : day !== null && day.tasks.length === 0 ? (
											<Said>Nothing was merged on this day.</Said>
										) : (
											<ul className="mt-2 flex flex-col gap-1 text-sm">
												{(day?.tasks ?? []).map((one) => (
													<li className="flex flex-wrap items-center gap-2" key={one.key}>
														<KeyLink
															kind="task"
															label={one.key}
															project={report.project}
															title={one.title}
														/>
														{one.size === null ? (
															<span className="badge badge-ghost badge-sm font-mono border-base-content/20">
																none
															</span>
														) : (
															<SizeChip size={one.size} />
														)}
														<span className="text-xs opacity-70">{`${one.points} points`}</span>
													</li>
												))}
											</ul>
										)}
									</section>
								)}
							</Card>
							<Card aside="estimate vs actual" name="Recently merged" title="Recently merged">
								{report.recent.length === 0 ? (
									<Said>Nothing sized has merged yet.</Said>
								) : (
									<div className="overflow-x-auto">
										<table className="table table-sm">
											<thead>
												<tr className="text-xs uppercase opacity-60">
													<th className="w-full">Task</th>
													<th className="whitespace-nowrap">Size</th>
													<th className="whitespace-nowrap text-right">Est.</th>
													<th className="whitespace-nowrap text-right">Actual</th>
													<th className="whitespace-nowrap text-right">Ratio</th>
												</tr>
											</thead>
											<tbody>
												{report.recent.map((one) => (
													<RecentRow project={report.project} key={one.key} task={one} />
												))}
											</tbody>
										</table>
									</div>
								)}
							</Card>
						</div>
						<div className="flex min-w-0 flex-col gap-4">
							{report.tasks != null && <TasksCard project={report.project} tasks={report.tasks} />}
							<Card aside="points merged" name="By feature" title="By feature">
								{report.features.length === 0 ? (
									<Said>No feature has points yet.</Said>
								) : (
									<ul className="flex flex-col gap-3">
										{report.features.map((one) => (
											<FeatureRow project={report.project} feature={one} key={one.key} />
										))}
									</ul>
								)}
							</Card>
							<Card aside="hours per size" name="Hours per point" title="Hours per point, learned">
								{report.models.length === 0 ? (
									<Said>Nothing has been learned yet.</Said>
								) : (
									<div className="overflow-x-auto">
										<table className="table table-sm">
											<thead>
												<tr className="text-xs uppercase opacity-60">
													<th>Model</th>
													<th className="text-right">H/pt</th>
													{["S", "M", "L", "XL"].map((size) => (
														<th
															className="hidden whitespace-nowrap text-right sm:table-cell"
															key={size}
														>
															{size}
														</th>
													))}
												</tr>
											</thead>
											<tbody>
												{report.models.map((one) => (
													<ModelRowView key={`${one.model}:${one.runner}`} row={one} />
												))}
											</tbody>
										</table>
									</div>
								)}
								<p className="text-xs opacity-60">
									Sizes are 1, 3, 5 and 8 points. Hours per point are learned per model from its
									merged tasks, once it has five; until then the project's average is used.
								</p>
							</Card>
						</div>
					</div>
				</>
			)}
		</Page>
	);
};
