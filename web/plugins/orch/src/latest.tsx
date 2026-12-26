import type { JsonObject, JsonValue, UIContext, WidgetProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import {
	type KeyboardEvent,
	type TouchEvent,
	useCallback,
	useEffect,
	useMemo,
	useRef,
	useState,
} from "react";
import { usePageProject } from "./hooks";
import { ago } from "./inbox/ago";
import { asArray, asNumber, asObject, asText, isRefusal, messageOf } from "./json";
import { Markdown } from "./markdown";
import { whenLiveBack } from "./stores/once";

/** One supervisor's summary, as `orch_reports` answers it (45.33). */
export interface Report {
	readonly id: string;
	readonly project: string;
	readonly author: string;
	readonly text: string;
	readonly at: string;
}

interface ReportsState {
	readonly loaded: boolean;
	readonly reports: readonly Report[];
	readonly total: number;
	readonly index: number;
	readonly newCount: number;
	readonly error: string | null;
	readonly refused: boolean;
}

const NO_REPORTS: ReportsState = {
	loaded: false,
	reports: [],
	total: 0,
	index: 0,
	newCount: 0,
	error: null,
	refused: false,
};

function parseReports(value: JsonValue | undefined): {
	reports: Report[];
	total: number;
} {
	const answer = asObject(value);
	const reports: Report[] = [];
	for (const item of asArray(answer.reports)) {
		const one = asObject(item);
		const id = asText(one.id);
		if (id === "") {
			continue;
		}
		reports.push({
			id,
			project: asText(one.project),
			author: asText(one.author),
			text: asText(one.text),
			at: asText(one.at),
		});
	}
	const stated = asNumber(answer.total, reports.length);
	return { reports, total: Math.max(stated, reports.length) };
}

/** Read every page of reports for one project (or all readable projects). */
async function readReports(
	ctx: UIContext,
	project: string,
): Promise<{ reports: Report[]; total: number }> {
	const all: Report[] = [];
	const seen = new Set<string>();
	let total = 0;
	for (let page = 0; page < 100; page += 1) {
		const request: JsonObject = { limit: 100, offset: all.length };
		if (project !== "") {
			request.project = project;
		}
		const parsed = parseReports(await ctx.call("orch_reports", request));
		total = Math.max(total, parsed.total);
		let added = false;
		for (const one of parsed.reports) {
			if (!seen.has(one.id)) {
				seen.add(one.id);
				all.push(one);
				added = true;
			}
		}
		if (!added || all.length >= total) {
			break;
		}
	}
	return { reports: all, total: Math.max(total, all.length) };
}

function exactTime(at: string): string {
	const date = new Date(at);
	return Number.isNaN(date.getTime()) ? at : date.toLocaleString();
}

function dayOf(at: string): string {
	return at.slice(0, 10);
}

/** How many raw lines a cut summary shows before "Show all". */
const CUT_AFTER = 24;

/** The dashboard's "Latest" section (45.33): the newest summary, its neighbours and the days. */
export const LatestWidget: Component<WidgetProps> = ({ ctx }) => {
	const page = usePageProject(ctx, "widget", {}, false);
	const ready = page.loaded && page.error === null && !page.none;
	const [state, setState] = useState<ReportsState>(NO_REPORTS);
	const [showAll, setShowAll] = useState(false);
	const [daysOpen, setDaysOpen] = useState(false);
	const sequence = useRef(0);
	const touchStart = useRef<{ x: number; y: number } | null>(null);

	const load = useCallback(async () => {
		sequence.current += 1;
		const seq = sequence.current;
		try {
			const { reports, total } = await readReports(ctx, page.project);
			if (seq !== sequence.current) {
				return;
			}
			setState((was) => {
				if (!was.loaded) {
					return {
						loaded: true,
						reports,
						total,
						index: 0,
						newCount: 0,
						error: null,
						refused: false,
					};
				}
				if (was.index === 0) {
					return {
						...was,
						loaded: true,
						reports,
						total,
						index: 0,
						newCount: 0,
						error: null,
						refused: false,
					};
				}
				const current = was.reports[was.index];
				const found =
					current === undefined ? -1 : reports.findIndex((one) => one.id === current.id);
				let index: number;
				if (found >= 0) {
					index = found;
				} else {
					index = Math.min(was.index, Math.max(0, reports.length - 1));
				}
				const known = new Set(was.reports.map((one) => one.id));
				const added = reports.slice(0, index).filter((one) => !known.has(one.id)).length;
				return {
					...was,
					loaded: true,
					reports,
					total,
					index,
					newCount: was.newCount + added,
					error: null,
					refused: false,
				};
			});
		} catch (error) {
			if (seq !== sequence.current) {
				return;
			}
			setState((was) =>
				isRefusal(error)
					? {
							...was,
							loaded: true,
							reports: [],
							total: 0,
							index: 0,
							error: messageOf(error),
							refused: true,
						}
					: {
							...was,
							loaded: true,
							error: messageOf(error),
						},
			);
		}
	}, [ctx, page.project]);

	useEffect(() => {
		setState(NO_REPORTS);
		setShowAll(false);
		setDaysOpen(false);
		if (!ready) {
			return;
		}
		void load();
		return () => {
			sequence.current += 1;
		};
	}, [ready, load]);

	useEffect(() => {
		if (!ready) {
			return;
		}
		const unsubscribe = ctx.events.subscribe("orch.report.written", (event) => {
			const data = asObject(event.data);
			if (page.project !== "" && asText(data.project) !== page.project) {
				return;
			}
			void load();
		});
		const liveBack = whenLiveBack(ctx, () => {
			void load();
		});
		const focused = (): void => {
			void load();
		};
		window.addEventListener("focus", focused);
		return () => {
			unsubscribe();
			liveBack();
			window.removeEventListener("focus", focused);
		};
	}, [ctx, page.project, ready, load]);

	const count = state.reports.length;
	const current = state.reports[state.index];
	const days = useMemo(() => {
		const seen: string[] = [];
		for (const one of state.reports) {
			const day = dayOf(one.at);
			if (day !== "" && !seen.includes(day)) {
				seen.push(day);
			}
		}
		return seen;
	}, [state.reports]);

	const go = (next: number): void => {
		if (count === 0) {
			return;
		}
		const clamped = Math.max(0, Math.min(count - 1, next));
		setState((was) => ({
			...was,
			index: clamped,
			newCount: clamped === 0 ? 0 : was.newCount,
		}));
	};

	const onKeyDown = (event: KeyboardEvent<HTMLElement>): void => {
		if (event.metaKey || event.ctrlKey || event.altKey) {
			return;
		}
		const target = event.target as HTMLElement | null;
		if (
			target !== null &&
			(target.tagName === "INPUT" ||
				target.tagName === "TEXTAREA" ||
				target.tagName === "SELECT" ||
				target.isContentEditable)
		) {
			return;
		}
		if (event.key === "ArrowLeft") {
			event.preventDefault();
			go(state.index + 1);
		} else if (event.key === "ArrowRight") {
			event.preventDefault();
			go(state.index - 1);
		}
	};

	const onTouchStart = (event: TouchEvent<HTMLElement>): void => {
		const touch = event.touches[0];
		touchStart.current = touch === undefined ? null : { x: touch.clientX, y: touch.clientY };
	};

	const onTouchEnd = (event: TouchEvent<HTMLElement>): void => {
		const start = touchStart.current;
		touchStart.current = null;
		const touch = event.changedTouches[0];
		if (start === null || touch === undefined) {
			return;
		}
		const dx = touch.clientX - start.x;
		const dy = touch.clientY - start.y;
		if (Math.abs(dx) < 40 || Math.abs(dx) <= Math.abs(dy)) {
			return;
		}
		if (dx < 0) {
			go(state.index + 1);
		} else {
			go(state.index - 1);
		}
	};

	if (!ready || state.refused) {
		return null;
	}

	const lines = current === undefined ? [] : current.text.split("\n");
	const over = lines.length > CUT_AFTER;
	const shown = over && !showAll ? lines.slice(0, CUT_AFTER).join("\n") : (current?.text ?? "");
	const manyProjects = page.projects.length > 1;
	const atNewest = state.index === 0;
	const atOldest = count === 0 || state.index >= count - 1;

	return (
		<section
			aria-label="Latest"
			// biome-ignore lint/a11y/noNoninteractiveTabindex: (the section takes focus so its arrow keys step through reports.)
			tabIndex={0}
			onKeyDown={onKeyDown}
			onTouchStart={onTouchStart}
			onTouchEnd={onTouchEnd}
			className="udl-card card-body w-full gap-3 p-4 focus:outline-none"
		>
			<div className="flex flex-wrap items-center justify-between gap-2">
				<h2 className="card-title text-base">Latest</h2>
				{count > 0 && (
					<div className="flex flex-wrap items-center gap-1">
						{!atNewest && (
							<button
								type="button"
								className="btn btn-ghost btn-sm"
								onClick={() => {
									go(0);
								}}
							>
								Newest
								{state.newCount > 0 && (
									<span className="badge badge-primary badge-sm ml-1">{`${state.newCount} new`}</span>
								)}
							</button>
						)}
						<button
							type="button"
							className="btn btn-ghost btn-sm"
							disabled={atOldest}
							onClick={() => {
								go(state.index + 1);
							}}
						>
							Older
						</button>
						<span className="min-w-16 text-center text-sm opacity-70" aria-live="polite">
							{`${state.index + 1} of ${Math.max(state.total, count)}`}
						</span>
						<button
							type="button"
							className="btn btn-ghost btn-sm"
							disabled={atNewest}
							onClick={() => {
								go(state.index - 1);
							}}
						>
							Newer
						</button>
						{days.length > 1 && (
							<div className="dropdown dropdown-end">
								<button
									type="button"
									className="btn btn-ghost btn-sm"
									aria-haspopup="menu"
									aria-expanded={daysOpen}
									onClick={() => {
										setDaysOpen((open) => !open);
									}}
								>
									Days
								</button>
								{daysOpen && (
									<div
										role="menu"
										aria-label="Days"
										className="menu dropdown-content bg-base-200 rounded-box z-20 mt-2 max-h-64 w-44 overflow-y-auto p-1 shadow"
									>
										{days.map((day) => (
											<button
												key={day}
												type="button"
												role="menuitem"
												className="btn btn-ghost btn-sm justify-start"
												onClick={() => {
													const found = state.reports.findIndex((one) => dayOf(one.at) === day);
													if (found >= 0) {
														go(found);
													}
													setDaysOpen(false);
												}}
											>
												{day}
											</button>
										))}
									</div>
								)}
							</div>
						)}
					</div>
				)}
			</div>
			{state.error !== null && <p className="text-sm text-error">{state.error}</p>}
			{state.error === null && count === 0 && (
				<p className="text-sm opacity-70">
					No summary yet: the supervisor's report of what is going on will stand here.
				</p>
			)}
			{state.error === null && current !== undefined && (
				<article className="flex min-w-0 flex-col gap-2">
					<div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5 text-xs opacity-70">
						<span className="font-semibold">{current.author}</span>
						<time dateTime={current.at} title={exactTime(current.at)}>
							{ago(current.at)}
						</time>
						{manyProjects && <span className="badge badge-ghost badge-sm">{current.project}</span>}
					</div>
					<div className="min-w-0">
						<Markdown compact text={shown} />
						{over && !showAll && (
							<button
								type="button"
								className="btn btn-ghost btn-sm mt-2"
								onClick={() => {
									setShowAll(true);
								}}
							>
								Show all
							</button>
						)}
					</div>
				</article>
			)}
		</section>
	);
};
