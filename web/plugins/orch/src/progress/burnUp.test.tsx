import { act, fireEvent, render, screen } from "@testing-library/react";
import { useState } from "react";
import { createRoot } from "react-dom/client";
import { describe, expect, it, vi } from "vitest";
import type { Forecast, SeriesPoint } from "../model";
import { BurnUp, type BurnUpProps, dayAt, niceStep, numbersAt, plot } from "./burnUp";

/** Three days of a fixed history: the scope grows once, and five points are merged. */
const SERIES: readonly SeriesPoint[] = [
	{ day: "2026-11-13", points: 10, merged: 0 },
	{ day: "2026-11-14", points: 10, merged: 3 },
	{ day: "2026-11-15", points: 20, merged: 2 },
];

/** What it is forecast to be done: likely on the 20th, between the 18th and the 22nd. */
const FORECAST: Forecast = {
	likely: "2026-11-20T00:00:00Z",
	early: "2026-11-18T00:00:00Z",
	late: "2026-11-22T00:00:00Z",
	unsized: 0,
};

const TODAY = new Date("2026-11-15T12:00:00Z");

describe("the burn-up's geometry (29.11)", () => {
	it("places each day, and the points merged up to it", () => {
		const drawn = plot(SERIES, FORECAST, TODAY);

		expect(drawn).not.toBeNull();
		expect(drawn?.merged).toHaveLength(3);
		// (The line is what is merged by the end of each day, not that day's own merge.)
		expect(drawn?.merged.map((one) => one.y)).toEqual([drawn?.y(0), drawn?.y(3), drawn?.y(5)]);
		// (The last day of the series is the last day of the merged line: nothing is drawn past
		// it as if it had merged more.)
		expect(drawn?.merged.at(-1)?.x).toBeCloseTo(drawn?.x(new Date("2026-11-15")) ?? 0, 5);
	});

	it("draws the scope as steps, at the points the tasks made by then come to", () => {
		const drawn = plot(SERIES, FORECAST, TODAY);

		// (A step per day: along at the day's scope, then up to the next day's.)
		expect(drawn?.scope).toHaveLength(5);
		expect(drawn?.scope.at(-1)?.y).toBeCloseTo(drawn?.y(20) ?? 0, 5);
	});

	it("runs the band from today to the forecast's early and late days, at the scope's end", () => {
		const drawn = plot(SERIES, FORECAST, TODAY);
		const band = drawn?.band ?? [];

		expect(band).toHaveLength(3);
		expect(band[1]?.x).toBeCloseTo(drawn?.x(new Date("2026-11-18")) ?? 0, 5);
		expect(band[2]?.x).toBeCloseTo(drawn?.x(new Date("2026-11-22")) ?? 0, 5);
		expect(band[1]?.y).toBeCloseTo(drawn?.y(20) ?? 0, 5);
		expect(band[2]?.y).toBeCloseTo(drawn?.y(20) ?? 0, 5);
	});

	it("carries the forecast from today's merged points to the scope's end on its likely day", () => {
		const drawn = plot(SERIES, FORECAST, TODAY);
		const forecast = drawn?.forecast ?? [];

		expect(forecast).toHaveLength(2);
		expect(forecast[0]?.y).toBeCloseTo(drawn?.y(5) ?? 0, 5);
		expect(forecast[1]?.x).toBeCloseTo(drawn?.x(new Date("2026-11-20")) ?? 0, 5);
		expect(forecast[1]?.y).toBeCloseTo(drawn?.y(20) ?? 0, 5);
	});

	it("keeps every point inside the chart, and ends its days at the forecast's last", () => {
		const drawn = plot(SERIES, FORECAST, TODAY);
		const points = [
			...(drawn?.merged ?? []),
			...(drawn?.scope ?? []),
			...(drawn?.forecast ?? []),
			...(drawn?.band ?? []),
		];

		expect(Math.max(...points.map((one) => one.x))).toBeLessThanOrEqual((drawn?.width ?? 0) - 16);
		expect(Math.min(...points.map((one) => one.x))).toBeGreaterThanOrEqual(40);
		expect(Math.min(...points.map((one) => one.y))).toBeGreaterThanOrEqual(0);
		expect(Math.max(...points.map((one) => one.y))).toBeLessThanOrEqual((drawn?.height ?? 0) - 30);
	});

	it("reads a nice top for the axis, and a tick for each step of it", () => {
		const drawn = plot(SERIES, FORECAST, TODAY);
		const values = (drawn?.yTicks ?? []).map((one) => one.value);

		expect(values[0]).toBe(0);
		expect(values.at(-1)).toBeGreaterThanOrEqual(20);
		expect(values).toEqual([...values].sort((one, two) => one - two));
	});

	it("starts the merged line at what was merged before the window, and says what is merged today", () => {
		// (A project whose first thirty days are not in the series: 100 points were merged before
		// the first day it holds.)
		const drawn = plot(SERIES, FORECAST, TODAY, undefined, 100);

		expect(drawn?.merged.map((one) => one.y)).toEqual([
			drawn?.y(100),
			drawn?.y(103),
			drawn?.y(105),
		]);
		expect(drawn?.todayPoints).toBe(105);
		expect(drawn?.top).toBeGreaterThanOrEqual(105);
	});

	it("rounds a scale's step up to the first of 1, 2, 2.5, 5 and 10 of its magnitude", () => {
		expect(niceStep(0)).toBe(1);
		expect(niceStep(1)).toBe(1);
		expect(niceStep(2)).toBe(2);
		expect(niceStep(2.5)).toBe(2.5);
		expect(niceStep(4)).toBe(5);
		expect(niceStep(8)).toBe(10);
		expect(niceStep(47)).toBe(50);
	});

	it("has nothing to draw with no days at all", () => {
		expect(plot([], FORECAST, TODAY)).toBeNull();
	});
});

describe("the burn-up (29.11)", () => {
	it("draws the three lines, the band, today, and the forecast's own date", () => {
		render(<BurnUp forecast={FORECAST} series={SERIES} today={TODAY} />);

		expect(screen.getByLabelText("merged")).toBeTruthy();
		expect(screen.getByLabelText("scope")).toBeTruthy();
		expect(screen.getByLabelText("forecast")).toBeTruthy();
		expect(screen.getByLabelText("likely range")).toBeTruthy();
		expect(screen.getByLabelText("today")).toBeTruthy();
		expect(screen.getByText("Fri 20 Nov")).toBeTruthy();
		expect(screen.getByText("scope 20")).toBeTruthy();
	});

	it("says the range without dates when the forecast has none, and draws nothing without a day", () => {
		const bare: Forecast = { likely: "", early: "", late: "", unsized: 0 };
		const { rerender } = render(<BurnUp forecast={bare} series={SERIES} today={TODAY} />);
		expect(screen.getByText("likely range")).toBeTruthy();

		rerender(<BurnUp forecast={bare} series={[]} today={TODAY} />);
		expect(screen.getByText("Nothing is sized yet, so there is no burn-up.")).toBeTruthy();
	});

	it("names the project's likely finish day in the readout, not a per-day forecast", () => {
		render(<BurnUp forecast={FORECAST} series={SERIES} today={TODAY} />);

		const readout = screen.getByLabelText("The burn-up's readout").textContent ?? "";
		expect(readout).toContain("likely done Fri 20 Nov");
		expect(readout).not.toContain("forecast");
	});
});

/** A burn-up whose day is held by the test, as the progress page holds it. */
function Controlled({ day: given = null, onDay, ...rest }: BurnUpProps) {
	const [day, setDay] = useState<string | null>(given);
	return (
		<BurnUp
			{...rest}
			day={day}
			onDay={(next) => {
				setDay(next);
				onDay?.(next);
			}}
		/>
	);
}

/** A chart's SVG with a real size, so a pointer's client x is its chart x. */
function sized(svg: Element): void {
	vi.spyOn(svg, "getBoundingClientRect").mockReturnValue({
		x: 0,
		y: 0,
		width: 720,
		height: 320,
		top: 0,
		right: 720,
		bottom: 320,
		left: 0,
		toJSON: () => ({}),
	});
}

describe("the burn-up's days (45.5)", () => {
	it("finds the day under a pointer at both ends, and the nearest between two", () => {
		const drawn = plot(SERIES, FORECAST, TODAY);
		if (drawn === null) {
			throw new Error("the fixture has days");
		}
		const first = drawn.x(new Date("2026-11-13"));
		const second = drawn.x(new Date("2026-11-14"));
		const last = drawn.x(new Date("2026-11-15"));
		expect(dayAt(drawn, 0)).toBe("2026-11-13");
		expect(dayAt(drawn, first)).toBe("2026-11-13");
		expect(dayAt(drawn, drawn.width)).toBe("2026-11-22");
		expect(dayAt(drawn, drawn.x(new Date("2026-11-20")))).toBe("2026-11-20");
		expect(drawn.days.at(-1)?.day).toBe("2026-11-22");
		expect(dayAt(drawn, last)).toBe("2026-11-15");
		expect(dayAt(drawn, first + (second - first) * 0.25)).toBe("2026-11-13");
		expect(dayAt(drawn, first + (second - first) * 0.75)).toBe("2026-11-14");
	});

	it("answers with the only day when there is one day of data", () => {
		const one: readonly SeriesPoint[] = [{ day: "2026-11-15", points: 10, merged: 0 }];
		const drawn = plot(one, FORECAST, TODAY);
		if (drawn === null) {
			throw new Error("one day is still a day");
		}
		expect(dayAt(drawn, 0)).toBe("2026-11-15");
		expect(dayAt(drawn, drawn.width)).toBe("2026-11-22");
	});

	it("moves the crosshair with the arrow keys, reads the day, and opens it with Enter", () => {
		const opened = vi.fn();
		render(<Controlled forecast={FORECAST} onOpenDay={opened} series={SERIES} today={TODAY} />);
		const svg = screen.getByLabelText("The burn-up's lines");
		sized(svg);
		// (It starts at the last day; left goes back a day, right forward again.)
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("15 Nov");
		fireEvent.keyDown(svg, { key: "ArrowLeft" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("14 Nov");
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain(
			"merged 3 that day, 3 in all",
		);
		fireEvent.keyDown(svg, { key: "Enter" });
		expect(opened).toHaveBeenCalledWith("2026-11-14");
		fireEvent.keyDown(svg, { key: "ArrowRight" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("15 Nov");
	});

	it("reads the merged total including what came before the window", () => {
		render(<Controlled baseline={100} forecast={FORECAST} series={SERIES} today={TODAY} />);
		const svg = screen.getByLabelText("The burn-up's lines");
		sized(svg);
		fireEvent.keyDown(svg, { key: "ArrowLeft" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain(
			"merged 3 that day, 103 in all",
		);
	});

	it("puts the crosshair on the day under the pointer, reads an empty day, and opens it with a click", () => {
		const opened = vi.fn();
		render(<Controlled forecast={FORECAST} onOpenDay={opened} series={SERIES} today={TODAY} />);
		const svg = screen.getByLabelText("The burn-up's lines");
		sized(svg);
		const drawn = plot(SERIES, FORECAST, TODAY);
		if (drawn === null) {
			throw new Error("the fixture has days");
		}
		fireEvent.pointerMove(svg, { clientX: drawn.x(new Date("2026-11-13")) });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("13 Nov");
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("merged 0");
		fireEvent.click(svg, { clientX: drawn.x(new Date("2026-11-13")) });
		expect(opened).toHaveBeenCalledWith("2026-11-13");
	});

	it("shows only the series it is told to show, and reads out only those", () => {
		render(<Controlled forecast={FORECAST} series={SERIES} today={TODAY} visible={["merged"]} />);
		expect(screen.getByLabelText("merged")).toBeTruthy();
		expect(screen.queryByLabelText("scope")).toBeNull();
		expect(screen.getByLabelText("The burn-up's readout").textContent).not.toContain("scope");
	});

	it("jumps to the first and last day with Home and End, and opens with Space", () => {
		const opened = vi.fn();
		render(<Controlled forecast={FORECAST} onOpenDay={opened} series={SERIES} today={TODAY} />);
		const svg = screen.getByLabelText("The burn-up's lines");
		fireEvent.keyDown(svg, { key: "Home" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("13 Nov");
		fireEvent.keyDown(svg, { key: " " });
		expect(opened).toHaveBeenCalledWith("2026-11-13");
		fireEvent.keyDown(svg, { key: "End" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("22 Nov");
	});

	it("does nothing on a pointer move before the chart has a size", () => {
		const opened = vi.fn();
		render(<Controlled forecast={FORECAST} onOpenDay={opened} series={SERIES} today={TODAY} />);
		const svg = screen.getByLabelText("The burn-up's lines");
		fireEvent.pointerMove(svg, { clientX: 100 });
		fireEvent.click(svg, { clientX: 100 });
		expect(opened).not.toHaveBeenCalled();
	});
});

describe("numbersAt (45.5)", () => {
	const report = {
		project: "udl",
		series: SERIES,
		points: 20,
		merged: 5,
		pace: 0.7,
		forecast: FORECAST,
		features: [],
		models: [],
		recent: [],
		estimate_ratio: 1,
		day: null,
	};

	it("gives the first day, a day without merges, and today's own numbers", () => {
		expect(numbersAt(report, 0, "2026-11-13")).toMatchObject({ total: 0, scope: 10, left: 10 });
		expect(numbersAt(report, 0, "2026-11-14")).toMatchObject({ total: 3, scope: 10, left: 7 });
		const today = numbersAt(report, 0, "2026-11-15");
		expect(today.total).toBe(report.merged);
		expect(today.scope).toBe(report.points);
		expect(today.pace).toBe(report.pace);
	});

	it("adds the baseline, follows a scope that grew and shrank, and the forecast line", () => {
		expect(numbersAt(report, 2, "2026-11-14").total).toBe(5);
		const grew = { ...report, series: [...SERIES, { day: "2026-11-16", points: 15, merged: 1 }] };
		expect(numbersAt(grew, 0, "2026-11-16").scope).toBe(15);
		const inForecast = numbersAt(report, 0, "2026-11-18");
		expect(inForecast.total).toBeGreaterThan(5);
		expect(inForecast.total).toBeLessThan(20);
		expect(numbersAt(report, 0, "2026-11-22").total).toBe(20);
	});
});

describe("the burn-up's forecast days and its day owner (45.5)", () => {
	it("moves to a forecast day and does not open a day to come", () => {
		const opened = vi.fn();
		const onDay = vi.fn();
		render(
			<Controlled
				day={null}
				forecast={FORECAST}
				onDay={onDay}
				onOpenDay={opened}
				series={SERIES}
				today={TODAY}
			/>,
		);
		const svg = screen.getByLabelText("The burn-up's lines");
		sized(svg);
		const drawn = plot(SERIES, FORECAST, TODAY);
		if (drawn === null) {
			throw new Error("the fixture has days");
		}
		fireEvent.pointerMove(svg, { clientX: drawn.x(new Date("2026-11-20")) });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("20 Nov");
		fireEvent.click(svg, { clientX: drawn.x(new Date("2026-11-20")) });
		expect(opened).not.toHaveBeenCalled();
		fireEvent.keyDown(svg, { key: "End" });
		fireEvent.keyDown(svg, { key: "Enter" });
		expect(opened).not.toHaveBeenCalled();
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("22 Nov");
	});

	it("reads the chosen day's total from the numbers it is given", () => {
		render(
			<BurnUp
				day="2026-11-14"
				forecast={FORECAST}
				numbers={{ total: 103, scope: 10, share: 100, left: 0, pace: null, expected: 103 }}
				onDay={() => {}}
				series={SERIES}
				today={TODAY}
			/>,
		);
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain(
			"merged 3 that day, 103 in all",
		);
	});

	it("puts both numbers at their own line at the chosen day", () => {
		const { container } = render(
			<BurnUp
				day="2026-11-14"
				forecast={FORECAST}
				numbers={{ total: 3, scope: 10, share: 30, left: 7, pace: null, expected: 3 }}
				onDay={() => {}}
				series={SERIES}
				today={TODAY}
			/>,
		);
		const drawn = plot(SERIES, FORECAST, TODAY);
		if (drawn === null) {
			throw new Error("the fixture has days");
		}
		const texts = Array.from(container.querySelectorAll("text"));
		const merged = texts.find((one) => one.textContent === "3");
		const scope = texts.find((one) => one.textContent === "scope 10");
		expect(Number(merged?.getAttribute("y"))).toBeCloseTo(drawn.y(3) - 8, 5);
		expect(Number(scope?.getAttribute("y"))).toBeCloseTo(drawn.y(10) - 6, 5);
	});

	it("keeps a touch's day until a tap outside, and lets a mouse leave", () => {
		render(<Controlled forecast={FORECAST} series={SERIES} today={TODAY} />);
		const svg = screen.getByLabelText("The burn-up's lines");
		sized(svg);
		const drawn = plot(SERIES, FORECAST, TODAY);
		if (drawn === null) {
			throw new Error("the fixture has days");
		}
		fireEvent.pointerMove(svg, { clientX: drawn.x(new Date("2026-11-14")) });
		fireEvent.pointerLeave(svg, { pointerType: "touch" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("14 Nov");
		fireEvent.pointerDown(document.body);
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("15 Nov");
		fireEvent.pointerMove(svg, { clientX: drawn.x(new Date("2026-11-14")) });
		fireEvent.pointerLeave(svg, { pointerType: "mouse" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("15 Nov");
	});

	it("keeps a day chosen in a shadow root when a pointer goes down inside the chart", () => {
		const host = document.createElement("div");
		document.body.append(host);
		const shadow = host.attachShadow({ mode: "open" });
		const mount = document.createElement("div");
		shadow.append(mount);
		const root = createRoot(mount);
		try {
			act(() => {
				root.render(<Controlled forecast={FORECAST} series={SERIES} today={TODAY} />);
			});
			const svg = shadow.querySelector('[aria-label="The burn-up\'s lines"]');
			if (svg === null) throw new Error("the chart is in the shadow root");
			sized(svg);
			const drawn = plot(SERIES, FORECAST, TODAY);
			if (drawn === null) throw new Error("the fixture has days");
			const readout = (): string =>
				shadow.querySelector('[aria-label="The burn-up\'s readout"]')?.textContent ?? "";
			fireEvent.pointerMove(svg, { clientX: drawn.x(new Date("2026-11-14")) });
			expect(readout()).toContain("14 Nov");
			fireEvent.pointerDown(svg, { clientX: drawn.x(new Date("2026-11-14")) });
			expect(readout()).toContain("14 Nov");
		} finally {
			act(() => root.unmount());
			host.remove();
		}
	});

	it("announces the readout only after it rests, while what is seen changes at once", () => {
		vi.useFakeTimers();
		try {
			render(<Controlled forecast={FORECAST} series={SERIES} today={TODAY} />);
			const svg = screen.getByLabelText("The burn-up's lines");
			sized(svg);
			const drawn = plot(SERIES, FORECAST, TODAY);
			if (drawn === null) {
				throw new Error("the fixture has days");
			}
			const announcement = screen.getByLabelText("The burn-up's readout announcement");
			fireEvent.pointerMove(svg, { clientX: drawn.x(new Date("2026-11-14")) });
			expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("14 Nov");
			expect(announcement.textContent).not.toContain("14 Nov");
			act(() => {
				vi.advanceTimersByTime(500);
			});
			expect(announcement.textContent).toContain("14 Nov");
		} finally {
			vi.useRealTimers();
		}
	});
});
