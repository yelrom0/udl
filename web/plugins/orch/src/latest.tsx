import type { JsonObject, JsonValue, UIContext, WidgetProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import {
	type KeyboardEvent,
	type TouchEvent,
	useCallback,
	useEffect,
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

interface Page {
	readonly reports: Report[];
	readonly total: number;
	readonly newer: number;
	readonly oldestAt: string | null;
}

interface ReportsState {
	readonly loaded: boolean;
	readonly reports: readonly Report[];
	readonly total: number;
	readonly newer: number;
	readonly oldestAt: string | null;
	readonly index: number;
	readonly newCount: number;
	readonly error: string | null;
	readonly refused: boolean;
	readonly until: string | null;
	readonly loadingOlder: boolean;
}

const NO_REPORTS: ReportsState = {
	loaded: false,
	reports: [],
	total: 0,
	newer: 0,
	oldestAt: null,
	index: 0,
	newCount: 0,
	error: null,
	refused: false,
	until: null,
	loadingOlder: false,
};

function parseReports(value: JsonValue | undefined): Page {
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
	const oldest = asText(answer.oldest_at);
	return {
		reports,
		total: Math.max(stated, reports.length),
		newer: asNumber(answer.newer, 0),
		oldestAt: oldest === "" ? null : oldest,
	};
}

/** Read one page of reports (newest first), with the server's count and oldest date. */
async function readPage(
	ctx: UIContext,
	project: string,
	options: { limit: number; offset: number; until?: string | null },
): Promise<Page> {
	const request: JsonObject = { limit: options.limit, offset: options.offset };
	if (project !== "") {
		request.project = project;
	}
	if (options.until !== undefined && options.until !== null && options.until !== "") {
		request.until = options.until;
	}
	return parseReports(await ctx.call("orch_reports", request));
}

function exactTime(at: string): string {
	const date = new Date(at);
	return Number.isNaN(date.getTime()) ? at : date.toLocaleString();
}

function localDate(at: string | Date): string {
	const date = typeof at === "string" ? new Date(at) : at;
	if (Number.isNaN(date.getTime())) {
		return "";
	}
	const month = String(date.getMonth() + 1).padStart(2, "0");
	const day = String(date.getDate()).padStart(2, "0");
	return `${date.getFullYear()}-${month}-${day}`;
}

/** The end of a local day (exclusive), as UTC for the server's `until`. */
function endOfLocalDay(day: string): string | null {
	const [year, month, date] = day.split("-").map(Number);
	if (year === undefined || month === undefined || date === undefined) {
		return null;
	}
	if (!Number.isFinite(year) || !Number.isFinite(month) || !Number.isFinite(date)) {
		return null;
	}
	return new Date(year, month - 1, date + 1, 0, 0, 0, 0).toISOString();
}

/** How many raw lines a cut summary shows before "Show all". */
const CUT_AFTER = 24;

/** The dashboard's "Latest" section (45.33): the newest summary, its neighbours and the days. */
export const LatestWidget: Component<WidgetProps> = ({ ctx }) => {
	const page = usePageProject(ctx, "widget", {}, false);
	const ready = page.loaded && page.error === null && !page.none;
	const [state, setState] = useState<ReportsState>(NO_REPORTS);
	const [showAll, setShowAll] = useState(false);
	const [day, setDay] = useState("");
	const [, setTick] = useState(0);
	const sequence = useRef(0);
	const olderSequence = useRef(0);
	const touchStart = useRef<{ x: number; y: number } | null>(null);

	const loadFirst = useCallback(
		async (until: string | null) => {
			sequence.current += 1;
			olderSequence.current += 1;
			const mine = sequence.current;
			try {
				const answer = await readPage(ctx, page.project, {
					limit: 10,
					offset: 0,
					until,
				});
				if (mine !== sequence.current) {
					return;
				}
				setState((was) => ({
					...was,
					loaded: true,
					reports: answer.reports,
					total: answer.total,
					newer: answer.newer,
					oldestAt: answer.oldestAt ?? was.oldestAt,
					index: 0,
					newCount: 0,
					error: null,
					refused: false,
					until,
					loadingOlder: false,
				}));
			} catch (error) {
				if (mine !== sequence.current) {
					return;
				}
				setState((was) =>
					isRefusal(error)
						? {
								...was,
								loaded: true,
								reports: [],
								total: 0,
								newer: 0,
								index: 0,
								error: messageOf(error),
								refused: true,
								loadingOlder: false,
							}
						: {
								...was,
								loaded: true,
								error: messageOf(error),
								loadingOlder: false,
							},
				);
			}
		},
		[ctx, page.project],
	);

	/** An event or a focus asks only for the newest ones again. */
	const refreshNewest = useCallback(async () => {
		sequence.current += 1;
		const mine = sequence.current;
		try {
			const answer = await readPage(ctx, page.project, { limit: 10, offset: 0 });
			if (mine !== sequence.current) {
				return;
			}
			setState((was) => {
				if (!was.loaded) {
					return {
						...was,
						loaded: true,
						reports: answer.reports,
						total: answer.total,
						newer: 0,
						oldestAt: answer.oldestAt ?? was.oldestAt,
						index: 0,
						newCount: 0,
						error: null,
						refused: false,
						loadingOlder: false,
					};
				}
				if (was.until !== null) {
					const added = Math.max(0, answer.total - was.total);
					return {
						...was,
						loaded: true,
						total: answer.total,
						newer: was.newer + added,
						oldestAt: answer.oldestAt ?? was.oldestAt,
						newCount: was.newCount + added,
						error: null,
						refused: false,
					};
				}
				const fresh = answer.reports;
				const freshIds = new Set(fresh.map((one) => one.id));
				const holdsAll = fresh.length >= answer.total;
				if (!was.reports.some((one) => freshIds.has(one.id))) {
					olderSequence.current += 1;
					return {
						...was,
						loaded: true,
						reports: fresh,
						total: answer.total,
						newer: 0,
						oldestAt: answer.oldestAt ?? was.oldestAt,
						index: 0,
						newCount: 0,
						error: null,
						refused: false,
						loadingOlder: false,
					};
				}
				const lastFresh = fresh[fresh.length - 1];
				const lastTime = lastFresh === undefined ? Number.NaN : new Date(lastFresh.at).getTime();
				const kept = was.reports.filter((one) => {
					if (freshIds.has(one.id)) {
						return false;
					}
					if (holdsAll || lastFresh === undefined) {
						return false;
					}
					const at = new Date(one.at).getTime();
					return Number.isNaN(at) || Number.isNaN(lastTime) || at <= lastTime;
				});
				const merged = [...fresh, ...kept];
				const known = new Set(was.reports.map((one) => one.id));
				const added = fresh.filter((one) => !known.has(one.id)).length;
				const currentId = was.reports[was.index]?.id;
				const found =
					currentId === undefined ? -1 : merged.findIndex((one) => one.id === currentId);
				const index =
					was.index === 0
						? 0
						: found >= 0
							? found
							: Math.min(was.index, Math.max(0, merged.length - 1));
				return {
					...was,
					loaded: true,
					reports: merged,
					total: answer.total,
					newer: 0,
					oldestAt: answer.oldestAt ?? was.oldestAt,
					index,
					newCount: index === 0 ? 0 : was.newCount + added,
					error: null,
					refused: false,
				};
			});
		} catch (error) {
			if (mine !== sequence.current) {
				return;
			}
			setState((was) =>
				isRefusal(error)
					? { ...was, loaded: true, refused: true, error: messageOf(error) }
					: { ...was, loaded: true, error: messageOf(error) },
			);
		}
	}, [ctx, page.project]);

	const loadMore = useCallback(async () => {
		if (!state.loaded || state.loadingOlder || state.refused) {
			return;
		}
		const filteredTotal = Math.max(0, state.total - state.newer);
		if (state.reports.length >= filteredTotal) {
			return;
		}
		olderSequence.current += 1;
		const mine = olderSequence.current;
		const until = state.until;
		const offset = state.reports.length;
		setState((was) => ({ ...was, loadingOlder: true }));
		try {
			const answer = await readPage(ctx, page.project, { limit: 10, offset, until });
			if (mine !== olderSequence.current) {
				return;
			}
			setState((was) => {
				const known = new Set(was.reports.map((one) => one.id));
				const more = answer.reports.filter((one) => !known.has(one.id));
				return {
					...was,
					reports: [...was.reports, ...more],
					total: answer.total,
					oldestAt: answer.oldestAt ?? was.oldestAt,
					error: null,
					loadingOlder: false,
				};
			});
		} catch (error) {
			if (mine !== olderSequence.current) {
				return;
			}
			setState((was) =>
				isRefusal(error)
					? { ...was, loaded: true, refused: true, error: messageOf(error), loadingOlder: false }
					: { ...was, loaded: true, error: messageOf(error), loadingOlder: false },
			);
		}
	}, [
		ctx,
		page.project,
		state.loaded,
		state.loadingOlder,
		state.refused,
		state.total,
		state.newer,
		state.reports.length,
		state.until,
	]);

	useEffect(() => {
		setState(NO_REPORTS);
		setShowAll(false);
		setDay("");
		if (!ready) {
			return;
		}
		void loadFirst(null);
		return () => {
			sequence.current += 1;
			olderSequence.current += 1;
		};
	}, [ready, loadFirst]);

	useEffect(() => {
		if (!ready) {
			return;
		}
		const unsubscribe = ctx.events.subscribe("orch.report.written", (event) => {
			const data = asObject(event.data);
			if (page.project !== "" && asText(data.project) !== page.project) {
				return;
			}
			void refreshNewest();
		});
		const liveBack = whenLiveBack(ctx, () => {
			void refreshNewest();
		});
		const focused = (): void => {
			void refreshNewest();
		};
		window.addEventListener("focus", focused);
		return () => {
			unsubscribe();
			liveBack();
			window.removeEventListener("focus", focused);
		};
	}, [ctx, page.project, ready, refreshNewest]);

	useEffect(() => {
		if (!ready) {
			return;
		}
		const timer = window.setInterval(() => {
			setTick((was) => was + 1);
		}, 60_000);
		return () => {
			window.clearInterval(timer);
		};
	}, [ready]);

	useEffect(() => {
		if (!state.loaded || state.refused || state.loadingOlder) {
			return;
		}
		const filteredTotal = Math.max(0, state.total - state.newer);
		if (state.index >= state.reports.length - 3 && state.reports.length < filteredTotal) {
			void loadMore();
		}
	}, [
		state.loaded,
		state.refused,
		state.loadingOlder,
		state.index,
		state.reports.length,
		state.total,
		state.newer,
		loadMore,
	]);

	const count = state.reports.length;
	const current = state.reports[state.index];
	const filteredTotal = Math.max(0, state.total - state.newer);
	const base = state.until !== null ? state.newer : 0;
	const position = base + state.index + 1;
	const totalShown = Math.max(state.total, count);
	const atNewest = state.until === null && state.index === 0;
	const atOldest = count === 0 || state.index >= filteredTotal - 1;
	const manyProjects = page.projects.length > 1;
	const oldestDay = state.oldestAt === null ? "" : localDate(state.oldestAt);
	const today = localDate(new Date());

	const go = (next: number): void => {
		if (count === 0) {
			return;
		}
		const clamped = Math.max(0, Math.min(count - 1, next));
		setState((was) => ({
			...was,
			index: clamped,
			newCount: clamped === 0 && was.until === null ? 0 : was.newCount,
		}));
	};

	const goNewest = (): void => {
		setDay("");
		setShowAll(false);
		if (state.until === null && state.reports.length > 0) {
			setState((was) => ({ ...was, index: 0, newCount: 0 }));
			return;
		}
		void loadFirst(null);
	};

	const pickDay = (value: string): void => {
		setDay(value);
		if (value === "") {
			void loadFirst(null);
			return;
		}
		const until = endOfLocalDay(value);
		if (until !== null) {
			void loadFirst(until);
		}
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
		let node = event.target as HTMLElement | null;
		while (node !== null && node !== event.currentTarget) {
			const style = window.getComputedStyle(node);
			if (
				(style.overflowX === "auto" || style.overflowX === "scroll") &&
				node.scrollWidth > node.clientWidth
			) {
				touchStart.current = null;
				return;
			}
			node = node.parentElement;
		}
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
		if (dx > 0) {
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

	return (
		<section
			aria-label="Latest"
			// biome-ignore lint/a11y/noNoninteractiveTabindex: (the section takes focus so its arrow keys step through reports.)
			tabIndex={0}
			onKeyDown={onKeyDown}
			onTouchStart={onTouchStart}
			onTouchEnd={onTouchEnd}
			className="udl-card card-body w-full gap-3 p-4 focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary"
		>
			<div className="flex items-center justify-between gap-2">
				<div className="flex min-w-0 items-center gap-2">
					<h2 className="card-title text-base">Latest</h2>
					{!atNewest && (
						<button type="button" className="btn btn-ghost btn-sm" onClick={goNewest}>
							Newest
						</button>
					)}
					{state.newCount > 0 && (
						<span className="badge badge-primary badge-sm">{`${state.newCount} new`}</span>
					)}
				</div>
				{count > 0 && (
					<label className="flex items-center gap-1 text-sm">
						<span className="sr-only">Go to a day</span>
						<input
							type="date"
							aria-label="Go to a day"
							className="input input-bordered input-sm w-36"
							min={oldestDay === "" ? undefined : oldestDay}
							max={today}
							value={day}
							onChange={(event) => {
								pickDay(event.target.value);
							}}
						/>
					</label>
				)}
			</div>
			{count > 0 && (
				<div className="flex w-full items-center justify-between gap-1">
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
					<span className="min-w-20 text-center text-sm opacity-70" aria-live="polite">
						{`${position} of ${totalShown}`}
					</span>
					<button
						type="button"
						className="btn btn-ghost btn-sm"
						disabled={state.index === 0}
						onClick={() => {
							go(state.index - 1);
						}}
					>
						Newer
					</button>
				</div>
			)}
			{state.error !== null && (
				<p role="alert" className="text-sm text-error">
					{state.error}
				</p>
			)}
			{count === 0 && state.error === null && (
				<p className="text-sm opacity-70">
					No summary yet: the supervisor's report of what is going on will stand here.
				</p>
			)}
			{current !== undefined && (
				<article className="flex min-h-32 min-w-0 flex-col gap-2">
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
