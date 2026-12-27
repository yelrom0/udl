import { fireEvent, render, screen, within } from "@testing-library/react";
import type { RouteProps } from "@udl/ui-sdk";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Forecast, SeriesPoint } from "../model";
import { chooseProject, setProjectCount } from "../stores/project";
import { fakeCtx, settle } from "../testing/fake";
import { plot } from "./burnUp";
import { ProgressPage } from "./progress";

/** When the page is drawn: the day the fixture's history ends (its series runs to 27 Nov), so
 * the "Since" choices it offers (14 and 90 days back) are the days the tests name. A real clock
 * made `2026-11-13` the fortnight's day only on 27 Nov UTC, and every run after it failed. */
const NOW = new Date("2026-11-27T12:00:00Z");

beforeEach(() => {
	vi.useFakeTimers({ toFake: ["Date"] });
	vi.setSystemTime(NOW);
	localStorage.clear();
	chooseProject("udl");
	setProjectCount(0);
});

afterEach(() => {
	vi.useRealTimers();
});

/** What the page's two calls answer: a project with a history, its features and its models. */
const ANSWERS: Record<string, unknown> = {
	orch_list_projects: {
		projects: [
			{ name: "udl", title: "udl" },
			{ name: "other", title: "Another" },
		],
	},
	orch_progress: {
		project: "udl",
		series: [
			{ day: "2026-11-13", points: 236, merged: 0 },
			{ day: "2026-11-14", points: 236, merged: 100 },
			{ day: "2026-11-27", points: 236, merged: 48 },
		],
		// (The whole scope, and all of the points merged: 40 of them before the window's days.)
		points: 236,
		merged: 148,
		pace: 20,
		forecast: {
			likely: "2026-11-29T00:00:00Z",
			early: "2026-11-27T00:00:00Z",
			late: "2026-12-01T00:00:00Z",
			unsized: 2,
		},
		tasks: {
			total: 601,
			by_state: {
				open: 283,
				queued: 7,
				in_progress: 38,
				blocked: 0,
				ready: 0,
				merged: 70,
				done: 200,
				moved: 0,
				cancelled: 3,
			},
		},
		features: [
			{
				key: "29",
				title: "Screens and the orch UI plugin",
				points: 26,
				merged: 8,
				forecast: {
					likely: "2026-11-27T00:00:00Z",
					early: "2026-11-25T00:00:00Z",
					late: "2026-11-29T00:00:00Z",
				},
			},
			{ key: "30", title: "Moving in", points: 12, merged: 12, forecast: null },
		],
		models: [
			{
				model: "deepseek-v4.1-flash",
				runner: "opencode",
				tasks: 41,
				hours_per_point: { hours: 0.9, source: "model" },
				hours_per_size: { S: 0.8, M: 2.7, L: 4.4, XL: 7.0 },
			},
			{
				model: "claude-opus-5-5",
				runner: "claude-code",
				tasks: 9,
				hours_per_point: { hours: 0.5, source: "project" },
				hours_per_size: { S: 0.4, M: 1.5, L: 2.6, XL: 4.1 },
			},
		],
		recent: [
			{
				key: "27.6",
				title: "Readiness",
				size: "L",
				estimate: "PT4H24M",
				actual: "PT5H6M",
			},
			{
				key: "28.2",
				title: "Human actions",
				size: "M",
				estimate: "PT2H42M",
				actual: "PT2H12M",
			},
			{
				key: "18.10",
				title: "An example UI plugin",
				size: "M",
				estimate: "PT2H42M",
				actual: "PT3H24M",
			},
		],
		estimate_ratio: 1.12,
	},
};

/** The chart's x for one of the fixture's days, so a click lands on it. */
function xOf(day: string): number {
	const answer = ANSWERS.orch_progress as {
		series: SeriesPoint[];
		forecast: Forecast;
	};
	const drawn = plot(answer.series, answer.forecast, NOW);
	if (drawn === null) {
		throw new Error("the fixture has days");
	}
	return drawn.x(new Date(day));
}

/** The page, drawn with a fake udl behind it and the search it was opened with. */
function drawn(search: Record<string, string> = {}) {
	// (udl echoes the project it was asked for, as `orch_progress` does.)
	const fake = fakeCtx((name, request) =>
		name === "orch_progress"
			? ({ ...(ANSWERS.orch_progress as object), project: request.project } as never)
			: (ANSWERS[name] as never),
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

/** The page, read once (the project first, then its progress). */
async function read(): Promise<void> {
	for (let turn = 0; turn < 4; turn += 1) {
		await settle();
	}
}

describe("the progress page (29.11)", () => {
	it("draws the four numbers: merged, the forecast, the pace and the estimate ratio", async () => {
		drawn();
		await read();

		const stat = within(
			screen.getByText("Merged", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(stat.getByText("148")).toBeTruthy();
		expect(screen.getByText("of 236 points · 63 %")).toBeTruthy();
		const ahead = within(
			screen.getByText("Forecast", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(ahead.getByText("Sun 29 Nov")).toBeTruthy();
		expect(ahead.getByText("±2 days · 88 points left")).toBeTruthy();
		const pace = within(screen.getByText("Pace").closest("fieldset") as HTMLElement);
		expect(pace.getByText("20 pts/day")).toBeTruthy();
		const estimates = within(screen.getByText("Estimates").closest("fieldset") as HTMLElement);
		expect(estimates.getByText("1.12×")).toBeTruthy();
	});

	it("draws the Tasks card: the total, done of the open work, and each state with tasks", async () => {
		drawn();
		await read();

		const card = within(screen.getByLabelText("Tasks"));
		expect(card.getByText("601 tasks")).toBeTruthy();
		expect(card.getByText("270 of 598 done")).toBeTruthy();
		const href = (name: RegExp) => {
			const link = card.getByRole("link", { name });
			return new URL(link.getAttribute("href") ?? "", "http://udl.test");
		};
		expect(href(/open/).pathname).toBe("/ui/p/orch/board");
		expect(href(/open/).searchParams.get("state")).toBe("open");
		expect(href(/open/).searchParams.get("project")).toBe("udl");
		expect(href(/in progress/).searchParams.get("state")).toBe("in_progress");
		expect(href(/cancelled/).searchParams.get("state")).toBe("cancelled");
		expect(card.queryByText("blocked")).toBeNull();
		expect(card.queryByText("ready")).toBeNull();
		expect(card.queryByText("moved")).toBeNull();
		expect(card.getByText("283")).toBeTruthy();
	});

	it("says one task in words when there is only one", async () => {
		const fake = fakeCtx((name, request) =>
			name === "orch_progress"
				? ({
						...(ANSWERS.orch_progress as object),
						project: request.project,
						tasks: {
							total: 1,
							by_state: {
								open: 1,
								queued: 0,
								in_progress: 0,
								blocked: 0,
								ready: 0,
								merged: 0,
								done: 0,
								moved: 0,
								cancelled: 0,
							},
						},
					} as never)
				: (ANSWERS[name] as never),
		);
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();

		const card = within(screen.getByLabelText("Tasks"));
		expect(card.getByText("1 task")).toBeTruthy();
		expect(card.getByText("0 of 1 done")).toBeTruthy();
		expect(card.getByRole("link", { name: /open/ })).toBeTruthy();
		expect(card.queryByText("queued")).toBeNull();
	});

	it("leaves the Tasks card out when an older udl did not send tasks", async () => {
		const { tasks: _tasks, ...older } = ANSWERS.orch_progress as Record<string, unknown>;
		const fake = fakeCtx((name, request) =>
			name === "orch_progress"
				? ({ ...older, project: request.project } as never)
				: (ANSWERS[name] as never),
		);
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();

		expect(screen.queryByLabelText("Tasks")).toBeNull();
		expect(screen.queryByText("Tasks")).toBeNull();
	});

	it("draws the burn-up, the features, the tasks merged lately and the learned hours", async () => {
		drawn();
		await read();

		expect(screen.getByLabelText("The burn-up's lines")).toBeTruthy();
		const features = within(screen.getByLabelText("By feature"));
		expect(features.getByText("Screens and the orch UI plugin")).toBeTruthy();
		expect(features.getByText("8 of 26 points")).toBeTruthy();
		expect(features.getByText("done")).toBeTruthy();
		const merged = within(screen.getByLabelText("Recently merged"));
		expect(merged.getByText("27.6")).toBeTruthy();
		expect(merged.getByText("4.4 h")).toBeTruthy();
		expect(merged.getByText("5.1 h")).toBeTruthy();
		expect(merged.getByText("1.16×")).toBeTruthy();
		const models = within(screen.getByLabelText("Hours per point"));
		expect(models.getByText("deepseek-v4.1-flash")).toBeTruthy();
		expect(models.getByText("opencode · 41 tasks")).toBeTruthy();
		expect(models.getByText("0.9")).toBeTruthy();
		expect(models.getByText("4.4")).toBeTruthy();
	});

	it("writes a duration it cannot read as no hours at all", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_progress"
				? ({
						...(ANSWERS.orch_progress as object),
						recent: [{ key: "1.1", title: "Odd", size: "S", estimate: "soon", actual: "PT2H" }],
					} as never)
				: (ANSWERS[name] as never),
		);
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();

		const merged = within(screen.getByLabelText("Recently merged"));
		expect(merged.getByText("0.0 h")).toBeTruthy();
		expect(merged.getByText("2.0 h")).toBeTruthy();
		// (No estimate is no ratio: a dash, not a green nothing.)
		expect(merged.getByText("–")).toBeTruthy();
	});

	it("counts the whole of the work, not only the days the window holds", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_progress"
				? ({
						...(ANSWERS.orch_progress as object),
						// (40 points merged before the series' first day.)
						series: [
							{ day: "2026-11-13", points: 236, merged: 60 },
							{ day: "2026-11-27", points: 236, merged: 48 },
						],
					} as never)
				: (ANSWERS[name] as never),
		);
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();

		const stat = within(
			screen.getByText("Merged", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(stat.getByText("148")).toBeTruthy();
		expect(stat.getByText("of 236 points · 63 %")).toBeTruthy();
	});

	it("starts the chart and the table's total at what was merged before the window", async () => {
		const fake = fakeCtx((name, request) =>
			name === "orch_progress"
				? ({
						...(ANSWERS.orch_progress as object),
						project: request.project,
						series: [
							{ day: "2026-11-13", points: 236, merged: 60 },
							{ day: "2026-11-27", points: 236, merged: 48 },
						],
					} as never)
				: (ANSWERS[name] as never),
		);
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
		fireEvent.click(svg, { clientX: 0 });
		await read();
		expect(screen.getByLabelText("The burn-up's readout").textContent).toContain(
			"merged 60 that day, 100 in all",
		);

		fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
		const table = within(screen.getByLabelText("The burn-up as a table"));
		const first = table.getByText("Fri 13 Nov").closest("tr") as HTMLElement;
		expect(within(first).getByText("60")).toBeTruthy();
		expect(within(first).getByText("100")).toBeTruthy();
		const last = table.getByText("Fri 27 Nov").closest("tr") as HTMLElement;
		expect(within(last).getByText("48")).toBeTruthy();
		expect(within(last).getByText("148")).toBeTruthy();
	});

	it("colours a ratio: amber over 1.25×, green under 0.9×, and plain in between", async () => {
		drawn();
		await read();

		const merged = within(screen.getByLabelText("Recently merged"));
		expect(merged.getByText("1.16×").className).not.toContain("warning");
		expect(merged.getByText("0.81×").className).toContain("success");
		expect(merged.getByText("1.26×").className).toContain("warning");
	});

	it("keeps the project, the range and the series in the URL, and reads again when they change", async () => {
		const fake = fakeCtx((name, request) =>
			name === "orch_progress"
				? ({ ...(ANSWERS.orch_progress as object), project: request.project } as never)
				: (ANSWERS[name] as never),
		);
		const view = (search: Record<string, string>) => (
			<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={search} />
		);
		// (The shell navigates by drawing the page again with the new URL, which is what the
		// second change is made from.)
		const { rerender } = render(view({ project: "other" }));
		await read();
		fireEvent.change(screen.getByLabelText("Range"), { target: { value: "2w" } });
		await read();
		expect(fake.navigations.at(-1)).toBe(
			"/p/orch/progress?project=other&range=2w&series=merged,scope,forecast",
		);
		rerender(view({ project: "other", range: "2w" }));
		await read();
		expect(fake.calls.at(-1)?.request).toEqual({
			project: "other",
			since: "2026-11-13T00:00:00Z",
		});

		fireEvent.click(screen.getByRole("checkbox", { name: "Scope" }));
		await read();
		expect(fake.navigations.at(-1)).toBe(
			"/p/orch/progress?project=other&range=2w&series=merged,forecast",
		);
		rerender(view({ project: "other", range: "2w", series: "merged,forecast" }));
		await read();
		expect(screen.queryByLabelText("scope")).toBeNull();

		fireEvent.change(screen.getByLabelText("Range"), { target: { value: "all" } });
		await read();
		expect(fake.navigations.at(-1)).toBe(
			"/p/orch/progress?project=other&range=all&series=merged,forecast",
		);
		rerender(view({ project: "other", range: "all", series: "merged,forecast" }));
		await read();
		expect(fake.calls.at(-1)?.request).toEqual({ project: "other", all: true });
	});

	it("reads the project and range the URL names, with no project menu of its own", async () => {
		const fake = drawn({ project: "other", range: "all" });
		await read();

		expect(fake.calls.at(-1)?.request).toEqual({ project: "other", all: true });
		expect(screen.queryByLabelText("Project")).toBeNull();
		expect((screen.getByLabelText("Range") as HTMLSelectElement).value).toBe("all");
	});

	it("shows the same numbers as a table", async () => {
		drawn();
		await read();

		fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
		const table = within(screen.getByLabelText("The burn-up as a table"));
		const rows = table.getAllByRole("row").slice(1);
		expect(
			rows.map((row) =>
				within(row)
					.getAllByRole("cell")
					.map((one) => one.textContent),
			),
		).toEqual([
			["Fri 13 Nov", "0", "0", "236"],
			["Sat 14 Nov", "100", "100", "236"],
			["Fri 27 Nov", "48", "148", "236"],
		]);
		fireEvent.click(screen.getByRole("button", { name: "Show as a chart" }));
		expect(screen.getByLabelText("The burn-up's lines")).toBeTruthy();
	});

	it("opens a day's list of what was merged, with links, and says when a day is empty", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_progress_day") {
				if (request.day === "2026-11-14") {
					return {
						day: "2026-11-14",
						points: 5,
						tasks: [
							{
								key: "27.6",
								title: "Readiness",
								feature: "27",
								size: "L",
								points: 5,
								merged_at: "2026-11-14T12:00:00Z",
							},
							{
								key: "27.7",
								title: "Unsized",
								feature: "27",
								size: null,
								points: 0,
								merged_at: "2026-11-14T13:00:00Z",
							},
						],
					} as never;
				}
				return { day: request.day, points: 0, tasks: [] } as never;
			}
			if (name !== "orch_progress") {
				return ANSWERS[name] as never;
			}
			return { ...(ANSWERS.orch_progress as object), project: request.project } as never;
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
		fireEvent.click(svg, { clientX: xOf("2026-11-14") });
		await read();
		const opened = screen.getByLabelText("Merged on 14 Nov");
		expect(within(opened).getByRole("link", { name: /27\.6 Readiness/ })).toBeTruthy();
		expect(within(opened).getByText("5 points")).toBeTruthy();
		expect(within(opened).getByRole("link", { name: /27\.7 Unsized/ })).toBeTruthy();
		expect(within(opened).getByText("none")).toBeTruthy();
		expect(within(opened).getByText("0 points")).toBeTruthy();

		fireEvent.click(svg, { clientX: 40 });
		await read();
		const empty = screen.getByLabelText("Merged on 13 Nov");
		expect(within(empty).getByText("Nothing was merged on this day.")).toBeTruthy();
	});

	it("says it is reading when nothing is there after a moment", async () => {
		const fake = fakeCtx(() => new Promise(() => {}));
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		expect(screen.queryByText("Reading the progress…")).toBeNull();
		expect(await screen.findByText("Reading the progress…")).toBeTruthy();
	});

	it("says what a read failed with", async () => {
		const fake = fakeCtx(() => {
			throw new Error("udl is not answering");
		});
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();
		expect(screen.getByText("udl is not answering")).toBeTruthy();
	});

	it("says there is nothing to show when udl has no project", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [] } as never;
			}
			throw new Error(`should not be asked: ${name}`);
		});
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();

		expect(screen.getByText("No project yet, so there is nothing to measure.")).toBeTruthy();
		expect(screen.queryByRole("alert")).toBeNull();
		expect(screen.queryByText("There is no project to work in yet.")).toBeNull();
	});

	it("takes the last six weeks when the URL names a range it does not know", async () => {
		const fake = drawn({ range: "forever" });
		await read();

		expect((screen.getByLabelText("Range") as HTMLSelectElement).value).toBe("6w");
		expect(fake.calls.at(-1)?.request).toEqual({
			project: "udl",
			since: "2026-10-16T00:00:00Z",
		});
	});

	it("shows the error when a day's list could not be read, with the day named", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_progress_day") {
				throw new Error("udl is not answering");
			}
			if (name !== "orch_progress") {
				return ANSWERS[name] as never;
			}
			return { ...(ANSWERS.orch_progress as object), project: request.project } as never;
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
		fireEvent.click(svg, { clientX: xOf("2026-11-14") });
		await read();

		const opened = screen.getByLabelText("Merged on 14 Nov");
		expect(within(opened).getByText("Merged on Sat 14 Nov")).toBeTruthy();
		expect(within(opened).getByText("udl is not answering")).toBeTruthy();
		expect(within(opened).queryByText("Nothing was merged on this day.")).toBeNull();
	});

	it("keeps only the last day asked for when two answers arrive out of order", async () => {
		let answerDay14: ((value: never) => void) | undefined;
		let answerDay13: ((value: never) => void) | undefined;
		const fake = fakeCtx((name, request) => {
			if (name === "orch_progress_day") {
				if (request.day === "2026-11-14") {
					return new Promise<never>((done) => {
						answerDay14 = done;
					});
				}
				if (request.day === "2026-11-13") {
					return new Promise<never>((done) => {
						answerDay13 = done;
					});
				}
				return { day: request.day, points: 0, tasks: [] } as never;
			}
			if (name !== "orch_progress") {
				return ANSWERS[name] as never;
			}
			return { ...(ANSWERS.orch_progress as object), project: request.project } as never;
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
		fireEvent.click(svg, { clientX: xOf("2026-11-14") });
		fireEvent.click(svg, { clientX: 40 });
		answerDay13?.({ day: "2026-11-13", points: 0, tasks: [] } as never);
		await read();
		answerDay14?.({ day: "2026-11-14", points: 0, tasks: [] } as never);
		await read();

		expect(screen.getByLabelText("Merged on 13 Nov")).toBeTruthy();
		expect(screen.queryByLabelText("Merged on 14 Nov")).toBeNull();
	});

	it("drops a day's list when the range changes", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_progress_day") {
				if (request.day === "2026-11-14") {
					return {
						day: "2026-11-14",
						points: 5,
						tasks: [
							{
								key: "27.6",
								title: "Readiness",
								feature: "27",
								size: "L",
								points: 5,
								merged_at: "2026-11-14T12:00:00Z",
							},
						],
					} as never;
				}
				return { day: request.day, points: 0, tasks: [] } as never;
			}
			if (name !== "orch_progress") {
				return ANSWERS[name] as never;
			}
			return { ...(ANSWERS.orch_progress as object), project: request.project } as never;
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
		fireEvent.click(svg, { clientX: xOf("2026-11-14") });
		await read();
		expect(screen.getByLabelText("Merged on 14 Nov")).toBeTruthy();

		rerender(view({ range: "2w" }));
		await read();
		expect(screen.queryByLabelText("Merged on 14 Nov")).toBeNull();
	});

	it("drops a day's list when the project changes, even if its answer arrives later", async () => {
		let answerDay: ((value: never) => void) | undefined;
		const fake = fakeCtx((name, request) => {
			if (name === "orch_progress_day") {
				if (request.day === "2026-11-14") {
					return new Promise<never>((done) => {
						answerDay = done;
					});
				}
				return { day: request.day, points: 0, tasks: [] } as never;
			}
			if (name !== "orch_progress") {
				return ANSWERS[name] as never;
			}
			return { ...(ANSWERS.orch_progress as object), project: request.project } as never;
		});
		const view = (search: Record<string, string>) => (
			<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={search} />
		);
		const { rerender } = render(view({ range: "2w" }));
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
		fireEvent.click(svg, { clientX: xOf("2026-11-14") });
		rerender(view({ project: "other" }));
		await read();
		answerDay?.({ day: "2026-11-14", points: 0, tasks: [] } as never);
		await read();

		expect(screen.queryByLabelText("Merged on 14 Nov")).toBeNull();
		expect((screen.getByLabelText("Range") as HTMLSelectElement).value).toBe("6w");
	});

	it("keeps the last series ticked and disabled so the address never has none", async () => {
		const fake = fakeCtx((name, request) =>
			name === "orch_progress"
				? ({ ...(ANSWERS.orch_progress as object), project: request.project } as never)
				: (ANSWERS[name] as never),
		);
		const view = (search: Record<string, string>) => (
			<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={search} />
		);
		const { rerender } = render(view({ series: "merged,forecast" }));
		await read();

		fireEvent.click(screen.getByRole("checkbox", { name: "Forecast" }));
		expect(fake.navigations.at(-1)).toBe("/p/orch/progress?project=udl&range=6w&series=merged");
		rerender(view({ series: "merged" }));
		await read();
		const last = screen.getByRole("checkbox", { name: "Merged" }) as HTMLInputElement;
		expect(last.checked).toBe(true);
		expect(last.disabled).toBe(true);
		expect(fake.navigations).toHaveLength(1);
	});
});

describe("the progress page's chosen day (45.5)", () => {
	it("follows a forecast day, says Expected by, and opens nothing on it", async () => {
		drawn();
		await read();
		const svg = screen.getByLabelText("The burn-up's lines");
		fireEvent.keyDown(svg, { key: "ArrowRight" });
		fireEvent.keyDown(svg, { key: "ArrowRight" });
		await read();

		expect(screen.getByText("Expected by Sun 29 Nov", { selector: "legend" })).toBeTruthy();
		expect(screen.getByLabelText("Points merged").className).toContain("opacity-50");
		const forecast = within(
			screen.getByText("Forecast", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(forecast.getByText("±2 days from today · 0 points left on Sun 29 Nov")).toBeTruthy();
		const pace = within(
			screen.getByText("Pace", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(pace.getByText("points merged a day, over the 7 days up to Sun 29 Nov")).toBeTruthy();
		const estimates = within(
			screen.getByText("Estimates", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(estimates.getByText("actual ÷ estimate, last 20")).toBeTruthy();
		fireEvent.keyDown(svg, { key: "Enter" });
		await read();
		expect(screen.queryByRole("region", { name: /^Merged on / })).toBeNull();
	});

	it("says the pace is over the seven days up to a past day", async () => {
		drawn();
		await read();
		const svg = screen.getByLabelText("The burn-up's lines");
		fireEvent.keyDown(svg, { key: "ArrowLeft" });
		await read();

		expect(screen.getByText("Merged by Thu 26 Nov", { selector: "legend" })).toBeTruthy();
		expect(screen.getByLabelText("Points merged").className).not.toContain("opacity-50");
		const pace = within(
			screen.getByText("Pace", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(pace.getByText("points merged a day, over the 7 days up to Thu 26 Nov")).toBeTruthy();
		const forecast = within(
			screen.getByText("Forecast", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(forecast.getByText(/±2 days from today · .* points left on Thu 26 Nov/)).toBeTruthy();
	});

	it("puts the day back to today for the table, a new range and a new project", async () => {
		const fake = fakeCtx((name, request) =>
			name === "orch_progress"
				? ({ ...(ANSWERS.orch_progress as object), project: request.project } as never)
				: (ANSWERS[name] as never),
		);
		const view = (search: Record<string, string>) => (
			<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={search} />
		);
		const { rerender } = render(view({}));
		await read();
		const svg = screen.getByLabelText("The burn-up's lines");
		fireEvent.keyDown(svg, { key: "ArrowLeft" });
		await read();
		expect(screen.getByText("Merged by Thu 26 Nov", { selector: "legend" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
		await read();
		expect(screen.getByText("Merged", { selector: "legend" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Show as a chart" }));
		await read();
		const again = screen.getByLabelText("The burn-up's lines");
		fireEvent.keyDown(again, { key: "ArrowLeft" });
		await read();
		expect(screen.getByText("Merged by Thu 26 Nov", { selector: "legend" })).toBeTruthy();
		rerender(view({ range: "2w" }));
		await read();
		expect(screen.getByText("Merged", { selector: "legend" })).toBeTruthy();
		fireEvent.keyDown(screen.getByLabelText("The burn-up's lines"), { key: "ArrowLeft" });
		await read();
		expect(screen.getByText("Merged by Thu 26 Nov", { selector: "legend" })).toBeTruthy();
		rerender(view({ range: "2w", project: "other" }));
		await read();
		expect(screen.getByText("Merged", { selector: "legend" })).toBeTruthy();
	});

	it("keeps the numbers and the size cells on one line", async () => {
		drawn();
		await read();
		fireEvent.click(screen.getByRole("button", { name: "Show as a table" }));
		await read();
		const table = within(screen.getByLabelText("The burn-up as a table"));
		const total = table.getByText("148").closest("td") as HTMLElement;
		expect(total.className).toContain("whitespace-nowrap");
		const models = within(screen.getByLabelText("Hours per point"));
		const cell = models.getByText("4.4").closest("td") as HTMLElement;
		expect(cell.className).toContain("whitespace-nowrap");
	});
});

describe("the progress page's true progress (45.19)", () => {
	it("says no forecast yet, and draws no forecast line, when udl sends none", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_progress"
				? ({ ...(ANSWERS.orch_progress as object), forecast: null } as never)
				: (ANSWERS[name] as never),
		);
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();

		const forecast = within(
			screen.getByText("Forecast", { selector: "legend" }).closest("fieldset") as HTMLElement,
		);
		expect(forecast.getByText("–")).toBeTruthy();
		expect(forecast.getByText("no forecast yet · 88 points left")).toBeTruthy();
		expect(screen.queryByLabelText("forecast")).toBeNull();
		expect(screen.queryByLabelText("likely range")).toBeNull();
	});

	it("shows a feature's tasks and spans them by tasks when it has unsized tasks", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_progress"
				? ({
						...(ANSWERS.orch_progress as object),
						features: [
							{
								key: "29",
								title: "Screens",
								points: 5,
								merged: 3,
								tasks: 4,
								tasks_merged: 1,
								unsized: 3,
								forecast: null,
							},
							{
								key: "30",
								title: "Moving in",
								points: 12,
								merged: 12,
								tasks: 3,
								tasks_merged: 3,
								unsized: 0,
								forecast: null,
							},
						],
					} as never)
				: (ANSWERS[name] as never),
		);
		render(<ProgressPage ctx={fake.ctx} params={{}} path="progress" search={{}} />);
		await read();

		const features = within(screen.getByLabelText("By feature"));
		expect(features.getByText("1 of 4 tasks · 3 without a size")).toBeTruthy();
		expect(features.getByText("12 of 12 points")).toBeTruthy();
		const byTasks = features.getByLabelText("29: tasks merged") as HTMLProgressElement;
		expect({ value: byTasks.value, max: byTasks.max }).toEqual({ value: 1, max: 4 });
		const byPoints = features.getByLabelText("30: points merged") as HTMLProgressElement;
		expect({ value: byPoints.value, max: byPoints.max }).toEqual({ value: 12, max: 12 });
		expect(features.getByText("done")).toBeTruthy();
	});
});
