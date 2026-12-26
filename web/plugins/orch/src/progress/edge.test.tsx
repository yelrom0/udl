import { fireEvent, render, screen, within } from "@testing-library/react";
import type { RouteProps } from "@udl/ui-sdk";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Forecast, ProgressReport, SeriesPoint } from "../model";
import { progressStore } from "../stores/progress";
import { fakeCtx, settle } from "../testing/fake";
import { BurnUp, dayAt, numbersAt, plot } from "./burnUp";
import { ProgressPage } from "./progress";

const NOW = new Date("2026-11-27T12:00:00Z");
beforeEach(() => {
	vi.useFakeTimers({ toFake: ["Date"] });
	vi.setSystemTime(NOW);
});
afterEach(() => {
	vi.useRealTimers();
});

const SERIES: readonly SeriesPoint[] = [
	{ day: "2026-11-13", points: 10, merged: 0 },
	{ day: "2026-11-14", points: 10, merged: 3 },
	{ day: "2026-11-15", points: 20, merged: 2 },
];
const EMPTY_FORECAST: Forecast = { likely: "", early: "", late: "", unsized: 0 };
const BASE: ProgressReport = {
	project: "udl",
	series: SERIES,
	points: 20,
	merged: 5,
	pace: 2,
	forecast: EMPTY_FORECAST,
	features: [],
	models: [],
	recent: [],
	estimate_ratio: 1,
};

describe("the burn-up's empty and forecast edges (45.5)", () => {
	it("reads an empty report, a day before the series, a future day without a forecast, and a past week", () => {
		const empty: ProgressReport = {
			...BASE,
			series: [],
			points: 0,
			merged: 0,
			pace: 0,
		};
		expect(numbersAt(empty, 0, null)).toMatchObject({ total: 0, scope: 0, share: 0, left: 0 });
		expect(numbersAt(empty, 0, "2026-11-15").pace).toBeNull();

		expect(numbersAt(BASE, 0, "2026-11-12")).toMatchObject({ total: 0, scope: 10 });
		// (No forecast line to follow: a day to come is expected to hold what merged by today.)
		expect(numbersAt(BASE, 0, "2026-11-18")).toMatchObject({
			total: 5,
			scope: 20,
			share: 25,
			left: 15,
		});
		expect(numbersAt(BASE, 0, "2026-11-18").pace).toBeNull();
		expect(numbersAt(BASE, 0, "2026-11-21").pace).toBeCloseTo(2 / 7, 5);

		const late: ProgressReport = {
			...BASE,
			forecast: { likely: "2026-11-20T00:00:00Z", early: "", late: "", unsized: 0 },
		};
		expect(numbersAt(late, 0, "2026-11-25")).toMatchObject({ total: 20, scope: 20 });
		expect(numbersAt(late, 0, "2026-11-18").total).toBeGreaterThan(5);
	});

	function Held() {
		const [day, setDay] = useState<string | null>(null);
		return (
			<BurnUp
				day={day}
				forecast={BASE.forecast}
				onDay={setDay}
				series={SERIES}
				today={new Date("2026-11-15T12:00:00Z")}
			/>
		);
	}

	it("closes a chosen day with Escape and works without an onOpenDay", () => {
		render(<Held />);
		const svg = screen.getByLabelText("The burn-up's lines");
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
		fireEvent.keyDown(svg, { key: "ArrowLeft" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("14 Nov");
		fireEvent.keyDown(svg, { key: "Escape" });
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain("15 Nov");
		fireEvent.keyDown(svg, { key: "Enter" });
	});

	it("works without an onDay", () => {
		render(
			<BurnUp forecast={BASE.forecast} series={SERIES} today={new Date("2026-11-15T12:00:00Z")} />,
		);
		const svg = screen.getByLabelText("The burn-up's lines");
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
		fireEvent.keyDown(svg, { key: "ArrowLeft" });
		fireEvent.keyDown(svg, { key: "Enter" });
	});

	it("answers with no day when a chart has none", () => {
		const drawn = plot(SERIES, EMPTY_FORECAST, NOW);
		if (drawn === null) throw new Error("the fixture has days");
		expect(dayAt({ ...drawn, days: [] }, 0)).toBe("");
	});

	it("draws a scope without the merged line", () => {
		render(
			<BurnUp
				forecast={BASE.forecast}
				series={SERIES}
				today={new Date("2026-11-15T12:00:00Z")}
				visible={["scope"]}
			/>,
		);
		expect(screen.queryByLabelText("merged")).toBeNull();
		expect(screen.getByLabelText("scope")).toBeTruthy();
		expect(screen.getByLabelText("The burn-up's readout").textContent).not.toContain("merged");
	});

	it("writes one date for a one-day forecast range", () => {
		const same: Forecast = {
			likely: "2026-11-20T00:00:00Z",
			early: "2026-11-18T00:00:00Z",
			late: "2026-11-18T00:00:00Z",
			unsized: 0,
		};
		render(<BurnUp forecast={same} series={SERIES} today={new Date("2026-11-15T12:00:00Z")} />);
		expect(screen.getByText("likely range (18 Nov)")).toBeTruthy();
	});
});

function draw(report: ProgressReport, search: Record<string, string> = {}) {
	const fake = fakeCtx((name) =>
		name === "orch_progress"
			? (report as never)
			: ({ projects: [{ name: report.project, title: "udl" }] } as never),
	);
	const props: RouteProps & { ctx: typeof fake.ctx } = {
		path: "progress",
		params: {},
		search,
		ctx: fake.ctx,
	};
	render(<ProgressPage {...props} />);
	return fake;
}

async function read(): Promise<void> {
	for (let turn = 0; turn < 4; turn += 1) {
		await settle();
	}
}

describe("the progress page's empty edges (45.5)", () => {
	it("says what is empty and reads a report with no series, no forecast and no work", async () => {
		draw({ ...BASE, series: [], points: 0, merged: 0, forecast: null });
		await read();
		expect(screen.getByText("Nothing sized has merged yet.")).toBeTruthy();
		expect(screen.getByText("No feature has points yet.")).toBeTruthy();
		expect(screen.getByText("Nothing has been learned yet.")).toBeTruthy();
		expect(screen.getByText("Nothing is sized yet, so there is no burn-up.")).toBeTruthy();
		expect(screen.getByText("–")).toBeTruthy();
	});

	it("shows a zero-point feature, a feature without a forecast, and missing size hours", async () => {
		draw({
			...BASE,
			features: [
				{
					key: "1",
					title: "Empty",
					points: 0,
					merged: 0,
					tasks: 0,
					tasks_merged: 0,
					unsized: 0,
					forecast: null,
				},
				{
					key: "2",
					title: "Waiting",
					points: 4,
					merged: 1,
					tasks: 4,
					tasks_merged: 1,
					unsized: 2,
					forecast: null,
				},
			],
			models: [
				{
					model: "m",
					runner: "r",
					tasks: 1,
					hours_per_point: 1,
					rate_source: "model",
					hours_per_size: {},
				},
			],
			recent: [
				{
					key: "1.1",
					title: "One",
					size: "S",
					estimate: "PT1H",
					actual: "PT1H",
				},
			],
		});
		await read();
		expect(screen.getByText("No tasks yet")).toBeTruthy();
		expect(screen.getByText("1 of 4 tasks · 2 without a size")).toBeTruthy();
		expect(screen.getAllByText("–").length).toBeGreaterThan(0);
	});

	it("falls back to all series for an unknown series list, and opens no day without a project", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_progress"
				? ({ ...BASE, project: "" } as never)
				: ({ projects: [{ name: "udl", title: "udl" }] } as never),
		);
		render(
			<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{ series: "bogus" }} />,
		);
		await read();
		expect((screen.getByLabelText("Merged") as HTMLInputElement).checked).toBe(true);
		expect((screen.getByLabelText("Scope") as HTMLInputElement).checked).toBe(true);
		expect((screen.getByLabelText("Forecast") as HTMLInputElement).checked).toBe(true);
		fireEvent.change(screen.getByLabelText("Range"), { target: { value: "2w" } });
		expect(fake.navigations.at(-1)).toBe("/p/orch/progress?range=2w&series=merged,scope,forecast");
		const svg = screen.getByLabelText("The burn-up's lines");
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
		const drawn = plot(SERIES, EMPTY_FORECAST, NOW);
		if (drawn === null) throw new Error("the fixture has days");
		fireEvent.click(svg, { clientX: drawn.x(new Date("2026-11-14")) });
		await read();
		expect(fake.calls.some((one) => typeof one.request.day === "string")).toBe(false);
	});

	it("keeps the last series ticked even when its change asks for none", async () => {
		const fake = draw(BASE, { series: "merged" });
		await read();
		const last = screen.getByRole("checkbox", { name: "Merged" }) as HTMLInputElement;
		fireEvent.change(last, { target: { checked: false } });
		expect(fake.navigations).toHaveLength(0);
	});

	it("says a failed day read as it is when it is not an Error", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_progress_day") {
				return Promise.reject("udl refused the day");
			}
			if (name !== "orch_progress") {
				return { projects: [{ name: "udl", title: "udl" }] } as never;
			}
			return { ...BASE } as never;
		});
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();
		const svg = screen.getByLabelText("The burn-up's lines");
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
		const drawn = plot(SERIES, EMPTY_FORECAST, NOW);
		if (drawn === null) throw new Error("the fixture has days");
		fireEvent.click(svg, { clientX: drawn.x(new Date("2026-11-14")) });
		await read();
		const opened = screen.getByLabelText("Merged on 14 Nov");
		expect(within(opened).getByText("udl refused the day")).toBeTruthy();
	});

	it("ignores a late day error after another day was asked", async () => {
		let fail14: ((reason: unknown) => void) | undefined;
		const fake = fakeCtx((name, request) => {
			if (name === "orch_progress_day") {
				if (request.day === "2026-11-14") {
					return new Promise<never>((_, reject) => {
						fail14 = reject;
					});
				}
				return { day: request.day, points: 0, tasks: [] } as never;
			}
			if (name !== "orch_progress") {
				return { projects: [{ name: "udl", title: "udl" }] } as never;
			}
			return { ...BASE } as never;
		});
		const view = (search: Record<string, string>) => (
			<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={search} />
		);
		const { rerender } = render(view({}));
		await read();
		const svg = screen.getByLabelText("The burn-up's lines");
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
		const drawn = plot(SERIES, EMPTY_FORECAST, NOW);
		if (drawn === null) throw new Error("the fixture has days");
		fireEvent.click(svg, { clientX: drawn.x(new Date("2026-11-14")) });
		rerender(view({ range: "2w" }));
		await read();
		fail14?.(new Error("late"));
		await read();
		expect(screen.queryByText("late")).toBeNull();
		expect(screen.queryByLabelText("Merged on 14 Nov")).toBeNull();
	});
});

describe("the progress store's fallbacks (45.5)", () => {
	it("uses the default range for an unknown one and ignores an error after stop", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_progress"
				? ({ ...BASE } as never)
				: ({ projects: [{ name: "udl", title: "udl" }] } as never),
		);
		const { store, stop } = progressStore(fake.ctx, "udl", "forever");
		await settle();
		expect(fake.calls.at(-1)?.request).toEqual({
			project: "udl",
			since: "2026-10-16T00:00:00Z",
		});
		expect(store.getState().loaded).toBe(true);
		stop();

		let fail: ((reason: unknown) => void) | undefined;
		const failing = fakeCtx((name) =>
			name === "orch_progress"
				? (new Promise<never>((_, reject) => {
						fail = reject;
					}) as never)
				: ({ projects: [{ name: "udl", title: "udl" }] } as never),
		);
		const second = progressStore(failing.ctx, "udl", "2w");
		await settle();
		second.stop();
		fail?.(new Error("stopped"));
		await settle();
		expect(second.store.getState().loaded).toBe(false);
	});
});
