import { useEffect, useRef, useState } from "react";
import type { Forecast, ProgressReport, SeriesPoint } from "../model";

/** The chart's own size, in its viewBox's units (it is scaled to the card it sits in). */
export const SIZE = { width: 720, height: 320 } as const;

/** What is left around the plot for its axes: the ticks on the left, the days below. */
const PAD = { left: 40, right: 16, top: 20, bottom: 30 } as const;

/** One point of the plot, in the chart's own units. */
export interface Point {
	readonly x: number;
	readonly y: number;
}

/** A tick of an axis: where it is, and what it says. */
export interface Tick {
	readonly at: number;
	readonly value: number;
}

/** A day on the bottom axis, and what it is called there. */
export interface DayTick {
	readonly at: number;
	readonly label: string;
}

/** One day of the series, and where it sits on the chart. */
export interface DayPoint {
	readonly day: string;
	readonly at: number;
}

/** Everything `<BurnUp>` draws, worked out once so the drawing is only drawing. */
export interface Plotted {
	readonly width: number;
	readonly height: number;
	/** Every day from the series' first through the forecast's end, and where each is. */
	readonly days: readonly DayPoint[];
	/** The points merged by the end of each day of the series, in order. */
	readonly merged: readonly Point[];
	/** The scope as a step line: along a day's scope, then up to the next day's. */
	readonly scope: readonly Point[];
	/** Today's merged points, and the scope's end on the forecast's likely day. */
	readonly forecast: readonly Point[];
	/** The likely range: today's point, then the scope's end on its early and late days. */
	readonly band: readonly Point[];
	/** Today's own place, and the points merged by then (the baseline's included). */
	readonly today: Point;
	/** Today's day, as `YYYY-MM-DD`. */
	readonly todayDay: string;
	/** The points merged by today, baseline and all. */
	readonly todayPoints: number;
	/** The scope's points at its end (the number the forecast aims at). */
	readonly scopeAtEnd: number;
	readonly yTicks: readonly Tick[];
	readonly xTicks: readonly DayTick[];
	/** The top of the y axis: a round number at or above everything drawn. */
	readonly top: number;
	/** Where a day is on the chart. */
	x(day: Date): number;
	/** Where a number of points is on the chart. */
	y(points: number): number;
}

const MONTHS: readonly string[] = [
	"Jan",
	"Feb",
	"Mar",
	"Apr",
	"May",
	"Jun",
	"Jul",
	"Aug",
	"Sep",
	"Oct",
	"Nov",
	"Dec",
];

const WEEKDAYS: readonly string[] = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

const DAY = 86_400_000;

/** A day, read from `YYYY-MM-DD` or an ISO timestamp, at midnight UTC. */
function dayOf(text: string): Date {
	const day = /^\d{4}-\d{2}-\d{2}$/.test(text) ? new Date(`${text}T00:00:00Z`) : new Date(text);
	return new Date(Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate(), 0, 0, 0, 0));
}

/** A day's date and month, as the axis writes it (`13 Nov`). */
export function dayLabel(day: Date): string {
	return `${day.getUTCDate()} ${MONTHS[day.getUTCMonth()]}`;
}

/** A day with its weekday, as the forecast writes it (`Fri 20 Nov`). */
export function longDayLabel(day: Date): string {
	return `${WEEKDAYS[day.getUTCDay()]} ${dayLabel(day)}`;
}

/**
 * A step that divides a scale into round ticks (`50` for a top of 250, `5` for 20): the first
 * of 1, 2, 2.5, 5 and 10 of its magnitude at or above it. Nothing below one: an axis of no
 * points still has a tick at 1.
 */
export function niceStep(value: number): number {
	const positive = Math.max(value, 1);
	const magnitude = 10 ** Math.floor(Math.log10(positive));
	const ratio = positive / magnitude;
	const step = ratio <= 1 ? 1 : ratio <= 2 ? 2 : ratio <= 2.5 ? 2.5 : ratio <= 5 ? 5 : 10;
	return step * magnitude;
}

/** The series' day nearest a point on the chart (the last day when it has none). */
export function dayAt(drawn: Plotted, x: number): string {
	let found = drawn.days[0];
	let distance = Number.POSITIVE_INFINITY;
	for (const one of drawn.days) {
		const away = Math.abs(one.at - x);
		if (away < distance) {
			found = one;
			distance = away;
		}
	}
	return found?.day ?? "";
}

/**
 * The burn-up's geometry (29.11): the merged line, the scope's steps, the forecast and the band
 * it is likely to land in, from a project's series and its forecast. It answers nothing when
 * there is no day to draw — a project with no sized task has no burn-up yet.
 *
 * The days run from the series' first to the last of its days or the forecast's, so the forecast
 * is on the chart; the two series lines stop at the series' own last day, because past it nothing
 * is known to have merged.
 */
export function plot(
	series: readonly SeriesPoint[],
	forecast: Forecast | null,
	today: Date,
	size: { readonly width: number; readonly height: number } = SIZE,
	baseline = 0,
): Plotted | null {
	const first = series[0];
	const last = series.at(-1);
	if (first === undefined || last === undefined) {
		return null;
	}
	const start = dayOf(first.day);
	const lastDay = dayOf(last.day);
	const late = forecast === null || forecast.late === "" ? lastDay : dayOf(forecast.late);
	const likely = forecast === null || forecast.likely === "" ? lastDay : dayOf(forecast.likely);
	const end = new Date(Math.max(lastDay.getTime(), late.getTime(), likely.getTime()));
	const span = Math.max(end.getTime() - start.getTime(), DAY);
	const wide = size.width - PAD.left - PAD.right;
	const tall = size.height - PAD.top - PAD.bottom;
	const x = (day: Date): number => PAD.left + ((day.getTime() - start.getTime()) / span) * wide;

	let mergedBy = baseline;
	const merged: Point[] = [];
	let highest = Math.max(baseline, 0);
	for (const one of series) {
		mergedBy += one.merged;
		highest = Math.max(highest, mergedBy, one.points);
	}
	const scopeAtEnd = last.points;
	const step = niceStep(Math.max(highest, 1) / 5);
	const top = Math.max(step, Math.ceil(Math.max(highest, 1) / step) * step);
	const y = (points: number): number => PAD.top + tall - (points / top) * tall;

	mergedBy = baseline;
	for (const one of series) {
		mergedBy += one.merged;
		merged.push({ x: x(dayOf(one.day)), y: y(mergedBy) });
	}

	const scope: Point[] = [];
	series.forEach((one, index) => {
		const next = series[index + 1];
		scope.push({ x: x(dayOf(one.day)), y: y(one.points) });
		if (next !== undefined) {
			scope.push({ x: x(dayOf(next.day)), y: y(one.points) });
		}
	});

	const todayDay = dayOf(today.toISOString());
	const todayKey = todayDay.toISOString().slice(0, 10);
	const todayX = Math.min(Math.max(x(todayDay), PAD.left), PAD.left + wide);
	const upToToday = series.filter((one) => dayOf(one.day).getTime() <= todayDay.getTime());
	const mergedToday = baseline + upToToday.reduce((total, one) => total + one.merged, 0);
	const todayPoint = { x: todayX, y: y(mergedToday) };

	const earlyDay = forecast === null || forecast.early === "" ? todayDay : dayOf(forecast.early);
	// (No forecast: no line and no band, and the days end at the series' last — nothing is
	// invented for work nobody is on.)
	const forecastLine: Point[] =
		forecast === null ? [] : [todayPoint, { x: x(likely), y: y(scopeAtEnd) }];
	const band: Point[] =
		forecast === null
			? []
			: [todayPoint, { x: x(earlyDay), y: y(scopeAtEnd) }, { x: x(late), y: y(scopeAtEnd) }];

	const yTicks: Tick[] = [];
	for (let value = 0; value <= top; value += step) {
		yTicks.push({ at: y(value), value });
	}

	const dayCount = Math.round((end.getTime() - start.getTime()) / DAY);
	const every = Math.max(1, Math.ceil(dayCount / 8));
	const xTicks: DayTick[] = [];
	const dayPoints: DayPoint[] = [];
	for (let index = 0; index <= dayCount; index += 1) {
		const day = new Date(start.getTime() + index * DAY);
		dayPoints.push({ day: day.toISOString().slice(0, 10), at: x(day) });
		if (index % every === 0) {
			const lastOne = index + every > dayCount;
			xTicks.push({
				at: x(day),
				label: index === 0 || lastOne ? dayLabel(day) : `${day.getUTCDate()}`,
			});
		}
	}

	return {
		width: size.width,
		height: size.height,
		days: dayPoints,
		merged,
		scope,
		forecast: forecastLine,
		band,
		today: todayPoint,
		todayDay: todayKey,
		todayPoints: mergedToday,
		scopeAtEnd,
		yTicks,
		xTicks,
		top,
		x,
		y,
	};
}

/** The numbers the cards, the chart and the table show for one day (45.5). */
export interface DayNumbers {
	/** The points merged by the day (or forecast by it, past today). */
	readonly total: number;
	/** The scope's points that day (or today's, past today). */
	readonly scope: number;
	/** `total` as a whole percentage of `scope` (0 when the scope is empty). */
	readonly share: number;
	/** The scope's points still left at that day, never below zero. */
	readonly left: number;
	/** The points merged a day over the seven ending then (null when there are too few days). */
	readonly pace: number | null;
}

/**
 * What the progress page says for `day` (45.5): the points merged by it, the scope then, the
 * share and what is left, the pace of the seven days ending then, and the forecast line's points.
 * For today it is the report's own numbers. Past today it follows the forecast line to the scope.
 */
export function numbersAt(
	report: ProgressReport,
	baseline: number,
	day: string | null,
): DayNumbers {
	const series = report.series;
	const last = series.at(-1);
	const todayDay = last?.day ?? "";
	const chosen = day ?? todayDay;
	const upTo = series.filter((one) => one.day <= chosen);
	const mergedBy = baseline + upTo.reduce((sum, one) => sum + one.merged, 0);
	const scopeThen = upTo.at(-1)?.points ?? series[0]?.points ?? report.points;
	const todayScope = last?.points ?? report.points;
	const forecast = report.forecast;
	const likely = forecast === null || forecast.likely === "" ? "" : forecast.likely.slice(0, 10);
	const pastToday = todayDay !== "" && chosen > todayDay;
	let total = mergedBy;
	if (pastToday) {
		if (likely === "") {
			// (No forecast line to follow: a day to come has no more than what merged by today.)
			total = mergedBy;
		} else if (chosen >= likely) {
			total = todayScope;
		} else {
			const start = dayOf(todayDay).getTime();
			const end = dayOf(likely).getTime();
			const at = dayOf(chosen).getTime();
			const span = Math.max(end - start, DAY);
			const fraction = Math.min(Math.max((at - start) / span, 0), 1);
			total = report.merged + (todayScope - report.merged) * fraction;
		}
	}
	const scope = pastToday ? todayScope : scopeThen;
	const share = scope === 0 ? 0 : Math.round((total / scope) * 100);
	const left = Math.max(0, scope - total);
	let pace: number | null;
	if (chosen === todayDay) {
		pace = report.pace;
	} else {
		const first = series[0]?.day ?? "";
		if (first === "" || dayOf(chosen).getTime() - dayOf(first).getTime() < 6 * DAY) {
			pace = null;
		} else {
			const from = new Date(dayOf(chosen).getTime() - 6 * DAY).toISOString().slice(0, 10);
			const week = series.filter((one) => one.day >= from && one.day <= chosen);
			pace = week.reduce((sum, one) => sum + one.merged, 0) / 7;
		}
	}
	return {
		total,
		scope,
		share,
		left,
		pace,
	};
}

/** A list of points as an SVG `points` attribute. */
function drawn(points: readonly Point[]): string {
	return points.map((one) => `${one.x.toFixed(1)},${one.y.toFixed(1)}`).join(" ");
}

/** A series the burn-up may draw (45.5's three toggles). */
export type BurnUpSeries = "merged" | "scope" | "forecast";

/** What `<BurnUp>` is given: the series, the forecast (null: none), and the day that is today. */
export interface BurnUpProps {
	readonly series: readonly SeriesPoint[];
	readonly forecast: Forecast | null;
	readonly today: Date;
	/** The points merged before the series' first day (what a windowed series cannot hold). */
	readonly baseline?: number;
	/** Which series to draw (all of them when omitted). */
	readonly visible?: readonly BurnUpSeries[];
	/** Opens the day under the crosshair (a click, or Enter on the keyboard). */
	readonly onOpenDay?: (day: string) => void;
	/** Reports the day under the crosshair, or null when the pointer leaves (45.5). */
	readonly onDay?: (day: string | null) => void;
	/** The numbers for the chosen day, from `numbersAt` (45.5). */
	readonly numbers?: DayNumbers | undefined;
	/** The day chosen from outside, or null for today (45.5). */
	readonly day?: string | null;
}

/**
 * The burn-up (29.11): the scope, the points merged, the forecast to its likely day, and the
 * band it is likely to land in — two lines and a band, so no chart library. A pointer or the
 * arrow keys move a crosshair from day to day, and a click (or Enter) opens that day (45.5).
 */
export function BurnUp(props: BurnUpProps) {
	const drawnUp = plot(props.series, props.forecast, props.today, SIZE, props.baseline ?? 0);
	if (drawnUp === null) {
		return <p className="text-sm opacity-70">Nothing is sized yet, so there is no burn-up.</p>;
	}
	return <BurnUpChart {...props} drawnUp={drawnUp} />;
}

/** The drawn chart, with its pointer, keys, touch and readout. */
function BurnUpChart({
	series,
	forecast,
	baseline = 0,
	visible = ["merged", "scope", "forecast"],
	onOpenDay,
	onDay,
	numbers,
	day = null,
	drawnUp,
}: BurnUpProps & { readonly drawnUp: Plotted }) {
	const svgRef = useRef<SVGSVGElement>(null);
	const figureRef = useRef<HTMLElement>(null);
	const shows = new Set<BurnUpSeries>(visible);
	const days = drawnUp.days;
	const todayDay = drawnUp.todayDay;
	const activeDay = day ?? todayDay;
	const active =
		days.find((one) => one.day === activeDay) ??
		days.find((one) => one.day === todayDay) ??
		days[days.length - 1] ??
		null;
	const activeIndex = active === null ? -1 : days.findIndex((one) => one.day === active.day);
	const activeSeriesIndex =
		active === null ? -1 : series.findIndex((one) => one.day === active.day);
	const activePoint = activeSeriesIndex >= 0 ? series[activeSeriesIndex] : undefined;
	const likelyDay = forecast === null || forecast.likely === "" ? null : dayOf(forecast.likely);
	const earlyDay = forecast === null || forecast.early === "" ? null : dayOf(forecast.early);
	const lateDay = forecast === null || forecast.late === "" ? null : dayOf(forecast.late);
	const range =
		earlyDay === null || lateDay === null
			? ""
			: earlyDay.getTime() === lateDay.getTime()
				? dayLabel(earlyDay)
				: `${dayLabel(earlyDay)} – ${longDayLabel(lateDay)}`;
	const dayOfPointer = (clientX: number): string | null => {
		const svg = svgRef.current;
		if (svg === null) {
			return null;
		}
		const rect = svg.getBoundingClientRect();
		if (rect.width === 0) {
			return null;
		}
		return dayAt(drawnUp, ((clientX - rect.left) / rect.width) * drawnUp.width);
	};
	const choose = (next: string | null): void => {
		onDay?.(next);
	};
	const move = (by: number): void => {
		if (days.length === 0) {
			return;
		}
		const from = activeIndex < 0 ? days.length - 1 : activeIndex;
		const next = Math.min(Math.max(from + by, 0), days.length - 1);
		const found = days[next];
		if (found !== undefined) {
			choose(found.day);
		}
	};
	const readout: string[] = [];
	if (active !== null) {
		readout.push(longDayLabel(dayOf(active.day)));
		if (shows.has("merged")) {
			if (activePoint !== undefined) {
				const total =
					numbers === undefined
						? baseline +
							series.slice(0, activeSeriesIndex + 1).reduce((sum, point) => sum + point.merged, 0)
						: Math.round(numbers.total);
				readout.push(`merged ${activePoint.merged} that day, ${total} in all`);
			} else if (numbers !== undefined) {
				readout.push(`expected ${Math.round(numbers.total)} in all`);
			}
		}
		if (shows.has("scope")) {
			if (activePoint !== undefined) {
				readout.push(`scope ${activePoint.points}`);
			} else if (numbers !== undefined) {
				readout.push(`scope ${Math.round(numbers.scope)}`);
			}
		}
		if (shows.has("forecast") && likelyDay !== null) {
			readout.push(`likely done ${longDayLabel(likelyDay)}`);
		}
	}
	const readoutText = readout.join(" · ");
	const [announced, setAnnounced] = useState("");
	useEffect(() => {
		const timer = setTimeout(() => setAnnounced(readoutText), 500);
		return () => clearTimeout(timer);
	}, [readoutText]);
	useEffect(() => {
		const outside = (event: PointerEvent): void => {
			const figure = figureRef.current;
			if (figure !== null && event.composedPath().includes(figure)) {
				return;
			}
			onDay?.(null);
		};
		document.addEventListener("pointerdown", outside);
		return () => document.removeEventListener("pointerdown", outside);
	}, [onDay]);
	const chosen = day !== null && numbers !== undefined;
	const mergedLineY = numbers === undefined ? drawnUp.today.y : drawnUp.y(numbers.total);
	const scopeLineY =
		numbers === undefined ? drawnUp.y(drawnUp.scopeAtEnd) : drawnUp.y(numbers.scope);
	const mergedTextY = chosen ? mergedLineY - 8 : drawnUp.today.y - 8;
	const scopeTextY = chosen ? scopeLineY - 6 : drawnUp.y(drawnUp.scopeAtEnd) - 6;
	const mergedTextYAdjusted =
		chosen && Math.abs(mergedTextY - scopeTextY) < 18 ? mergedLineY + 16 : mergedTextY;
	return (
		<figure className="flex flex-col gap-2" ref={figureRef}>
			<button
				aria-label="The burn-up's chart"
				className="w-full cursor-crosshair border-0 bg-transparent p-0 text-left"
				onBlur={() => choose(null)}
				onClick={(event) => {
					const found = dayOfPointer(event.clientX);
					if (found !== null) {
						choose(found);
						if (found <= todayDay) {
							onOpenDay?.(found);
						}
					}
				}}
				onKeyDown={(event) => {
					if (event.key === "ArrowLeft") {
						event.preventDefault();
						move(-1);
					} else if (event.key === "ArrowRight") {
						event.preventDefault();
						move(1);
					} else if (event.key === "Home") {
						event.preventDefault();
						move(-days.length);
					} else if (event.key === "End") {
						event.preventDefault();
						move(days.length);
					} else if (event.key === "Escape") {
						event.preventDefault();
						choose(null);
					} else if ((event.key === "Enter" || event.key === " ") && active !== null) {
						event.preventDefault();
						if (active.day <= todayDay) {
							onOpenDay?.(active.day);
						}
					}
				}}
				onPointerLeave={(event) => {
					if (event.pointerType !== "touch") {
						choose(null);
					}
				}}
				onPointerMove={(event) => {
					const found = dayOfPointer(event.clientX);
					if (found !== null) {
						choose(found);
					}
				}}
				type="button"
			>
				<svg
					aria-label="The burn-up's lines"
					className="w-full"
					ref={svgRef}
					role="img"
					viewBox={`0 0 ${drawnUp.width} ${drawnUp.height}`}
				>
					{drawnUp.yTicks.map((tick) => (
						<g key={tick.value}>
							<line
								className="stroke-base-content/10"
								x1={PAD.left}
								x2={drawnUp.width - PAD.right}
								y1={tick.at}
								y2={tick.at}
							/>
							<text
								className="fill-base-content/60"
								textAnchor="end"
								x={PAD.left - 8}
								y={tick.at + 4}
							>
								{tick.value}
							</text>
						</g>
					))}
					{drawnUp.xTicks.map((tick) => (
						<text
							className="fill-base-content/60"
							key={tick.at}
							textAnchor="middle"
							x={tick.at}
							y={drawnUp.height - 8}
						>
							{tick.label}
						</text>
					))}
					{shows.has("forecast") && forecast !== null && (
						<polygon
							aria-label="likely range"
							className="fill-primary/15"
							points={drawn(drawnUp.band)}
						/>
					)}
					{shows.has("scope") && (
						<polyline
							aria-label="scope"
							className="fill-none stroke-base-content/60"
							points={drawn(drawnUp.scope)}
							strokeWidth={1.5}
						/>
					)}
					{shows.has("merged") && (
						<polyline
							aria-label="merged"
							className="fill-none stroke-primary"
							points={drawn(drawnUp.merged)}
							strokeWidth={2}
						/>
					)}
					{shows.has("forecast") && forecast !== null && (
						<polyline
							aria-label="forecast"
							className="fill-none stroke-primary"
							points={drawn(drawnUp.forecast)}
							strokeDasharray="6 5"
							strokeWidth={2}
						/>
					)}
					<line
						aria-label="today"
						className="stroke-base-content/40"
						strokeDasharray="4 4"
						x1={drawnUp.today.x}
						x2={drawnUp.today.x}
						y1={PAD.top}
						y2={drawnUp.height - PAD.bottom}
					/>
					<circle className="fill-primary" cx={drawnUp.today.x} cy={drawnUp.today.y} r={4} />
					<text
						className="fill-base-content"
						fontWeight={600}
						textAnchor="middle"
						x={
							active === null
								? drawnUp.today.x
								: Math.min(Math.max(active.at, PAD.left + 20), drawnUp.width - PAD.right - 20)
						}
						y={mergedTextYAdjusted}
					>
						{numbers === undefined ? drawnUp.todayPoints : Math.round(numbers.total)}
					</text>
					{shows.has("scope") && (
						<text
							className="fill-base-content/60"
							textAnchor="end"
							x={
								active === null
									? drawnUp.width - PAD.right
									: Math.min(Math.max(active.at, PAD.left + 50), drawnUp.width - PAD.right)
							}
							y={scopeTextY}
						>
							{`scope ${numbers === undefined ? drawnUp.scopeAtEnd : Math.round(numbers.scope)}`}
						</text>
					)}
					{shows.has("forecast") && likelyDay !== null && (
						<text
							className="fill-base-content"
							fontWeight={600}
							textAnchor="end"
							x={drawnUp.x(likelyDay)}
							y={drawnUp.y(drawnUp.scopeAtEnd) - 22}
						>
							{longDayLabel(likelyDay)}
						</text>
					)}
					{active !== null && (
						<>
							<line
								aria-label="crosshair"
								className="stroke-base-content/30"
								x1={active.at}
								x2={active.at}
								y1={PAD.top}
								y2={drawnUp.height - PAD.bottom}
							/>
							{shows.has("merged") &&
								activeSeriesIndex >= 0 &&
								drawnUp.merged[activeSeriesIndex] !== undefined && (
									<circle
										className="fill-primary stroke-base-100"
										cx={drawnUp.merged[activeSeriesIndex].x}
										cy={drawnUp.merged[activeSeriesIndex].y}
										r={4}
										strokeWidth={2}
									/>
								)}
						</>
					)}
				</svg>
			</button>
			<output
				aria-label="The burn-up's readout"
				aria-live="off"
				className="text-xs tabular-nums opacity-70"
			>
				{readoutText}
			</output>
			<output
				aria-label="The burn-up's readout announcement"
				aria-live="polite"
				className="sr-only"
			>
				{announced}
			</output>
			<figcaption className="flex flex-wrap items-center gap-4 text-xs opacity-70">
				{shows.has("merged") && (
					<span className="flex items-center gap-1">
						<span className="inline-block h-0.5 w-4 bg-primary" /> merged
					</span>
				)}
				{shows.has("scope") && (
					<span className="flex items-center gap-1">
						<span className="inline-block h-0.5 w-4 bg-base-content/60" /> scope
					</span>
				)}
				{shows.has("forecast") && (
					<>
						<span className="flex items-center gap-1">
							<span className="inline-block h-0.5 w-4 border-t-2 border-dashed border-primary" />{" "}
							forecast
						</span>
						<span className="flex items-center gap-1">
							<span className="inline-block h-3 w-4 bg-primary/15" />
							{range === "" ? "likely range" : `likely range (${range})`}
						</span>
					</>
				)}
			</figcaption>
		</figure>
	);
}
