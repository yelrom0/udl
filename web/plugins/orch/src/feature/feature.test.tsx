import { fireEvent, render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { fakeCtx, settle } from "../testing/fake";
import { FeaturePage } from "./feature";

/** What udl answers for 29: its spec, its tasks, one link and a note. */
const ANSWERS: Record<string, unknown> = {
	orch_get_feature: {
		feature: {
			key: "29",
			project: "udl",
			title: "Screens and the orch UI plugin",
			status: "active",
			spec: "## What it is\n\nThe screens.",
		},
		totals: { points: 13, points_merged: 5, points_ready: 3 },
		tasks: [
			{ key: "29.2", feature: "29", title: "The skeleton", state: "merged", size: "L" },
			{ key: "29.3", feature: "29", title: "The inbox", state: "in_progress", size: "M" },
		],
		links: [{ link_kind: "pull", url: "https://github.com/o/r/pull/80", title: "80", state: {} }],
		notes: [{ at: "2026-11-24T01:00:00Z", author: "claude", note_kind: "review", text: "ok" }],
	},
	orch_merge_list: {
		project: "udl",
		ready: [
			{
				task: "29.3",
				feature: "29",
				title: "The inbox",
				number: 99,
				url: "https://github.com/yelrom0/udl/pull/99",
			},
		],
		coming: [],
		held: [],
		done: [],
	},
	orch_progress: {
		project: "udl",
		features: [
			{ key: "29", title: "Screens", points: 13, merged: 5, forecast: { likely: "2026-12-01" } },
		],
		models: [],
		pace: 1.5,
	},
};

/** The page, drawn, once its read has answered. */
async function read() {
	await settle();
	await screen.findByRole("heading", { level: 1, name: "Feature 29" });
}

describe("a feature's page (29.5)", () => {
	it("draws the feature: its key, its title, its state, its points and its spec", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();

		expect(screen.getByText("Screens and the orch UI plugin")).toBeTruthy();
		expect(screen.getByText("active")).toBeTruthy();
		// (Its points, merged of all, and when they are likely done.)
		expect(screen.getByText("5 of 13 points")).toBeTruthy();
		expect(screen.getByText("likely Dec 1, 2026")).toBeTruthy();
		// (Its spec, as markdown.)
		expect(screen.getByRole("heading", { name: "What it is" })).toBeTruthy();
	});

	it("draws its tasks in order, each key a link to that task's page", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();

		const tasks = screen.getByRole("list", { name: "Tasks" });
		const rows = within(tasks).getAllByRole("listitem");
		expect(rows).toHaveLength(2);
		expect(rows[0]?.textContent).toContain("The skeleton");
		expect(rows[0]?.textContent).toContain("merged");
		expect(rows[0]?.textContent).toContain("L");
		expect(
			within(rows[1] as HTMLElement)
				.getByRole("link", { name: /^29\.3 / })
				.getAttribute("href"),
		).toBe("/ui/p/orch/tasks/29.3");
	});

	it("wears the pull open on a task as a chip on its row (Q-8)", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();

		const rows = within(screen.getByRole("list", { name: "Tasks" })).getAllByRole("listitem");
		// (29.3 has a pull ready to merge; 29.2 has none.)
		expect(
			within(rows[1] as HTMLElement)
				.getByRole("link", { name: /#99/ })
				.getAttribute("href"),
		).toBe("https://github.com/yelrom0/udl/pull/99");
		expect(within(rows[0] as HTMLElement).queryByRole("link", { name: /#/ })).toBeNull();
	});

	it("draws its links and its notes", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();

		expect(screen.getByRole("list", { name: "Links" }).textContent).toContain("#80");
		expect(screen.getByRole("list", { name: "Comments" }).textContent).toContain("ok");
	});

	it("saves its spec, and reads the feature again", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();
		const before = fake.calls.filter((one) => one.name === "orch_get_feature").length;

		fireEvent.click(
			within(screen.getByRole("region", { name: "Spec" })).getByRole("button", { name: "Edit" }),
		);
		fireEvent.change(screen.getByRole("textbox", { name: "Spec" }), {
			target: { value: "## New" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Save" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_set_feature")?.request).toEqual({
			key: "29",
			project: "udl",
			spec: "## New",
		});
		expect(fake.calls.filter((one) => one.name === "orch_get_feature").length).toBe(before + 1);
	});

	it("adds a task to the feature, and reads it again", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();

		fireEvent.change(screen.getByRole("textbox", { name: "Title" }), {
			target: { value: "A new page" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add task" }));
		await settle();

		// (No key: udl takes the feature's next one.)
		expect(fake.calls.find((one) => one.name === "orch_set_task")?.request).toEqual({
			feature: "29",
			project: "udl",
			title: "A new page",
		});
	});

	it("splits a task into the pieces typed", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();

		const row = within(screen.getByRole("list", { name: "Tasks" })).getAllByRole("listitem")[1];
		fireEvent.click(within(row as HTMLElement).getByRole("button", { name: "Split" }));
		fireEvent.change(screen.getByRole("textbox", { name: "Pieces" }), {
			target: { value: "The inbox page\nThe inbox store" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Split task" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_split_task")?.request).toEqual({
			key: "29.3",
			project: "udl",
			into: [{ title: "The inbox page" }, { title: "The inbox store" }],
		});
	});

	it("says what udl answered when the feature cannot be read", async () => {
		const fake = fakeCtx(() => {
			throw new Error("no such feature: '99'");
		});
		render(<FeaturePage ctx={fake.ctx} params={{ key: "99" }} path="features/$key" search={{}} />);

		expect(await screen.findByText(/no such feature/)).toBeTruthy();
	});
});

describe("a feature's contents and folding (29.14)", () => {
	const WITH_HEADINGS: Record<string, unknown> = {
		...ANSWERS,
		orch_get_feature: {
			...((ANSWERS.orch_get_feature as Record<string, unknown>) ?? {}),
			feature: {
				key: "29",
				project: "udl",
				title: "Screens and the orch UI plugin",
				status: "active",
				spec: "## What it is\n\n### What it does\n\ntext",
			},
		},
	};

	async function draw(): Promise<void> {
		const fake = fakeCtx((name) => WITH_HEADINGS[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await settle();
	}

	it("lists its sections, a spec's headings nested under the spec", async () => {
		await draw();
		const nav = screen.getByRole("navigation", { name: "Contents" });
		const links = Array.from(nav.querySelectorAll("a")).map((one) => [
			one.textContent,
			one.getAttribute("href"),
		]);
		expect(links).toEqual([
			["Spec", "#spec"],
			["What it does", "#spec-what-it-does"],
			["Tasks", "#tasks"],
			["Comments", "#notes"],
			["Links", "#links"],
			["Progress", "#progress"],
		]);
		// (Every entry is an anchor on the page itself.)
		for (const [, href] of links) {
			expect(document.getElementById((href ?? "").slice(1))).not.toBeNull();
		}
	});

	it("folds Notes from its header, and unfolds it from the contents", async () => {
		await draw();
		const notes = screen.getByRole("region", { name: "Comments" });
		const header = within(notes).getByRole("button", { name: "Comments" });
		expect(header.getAttribute("aria-expanded")).toBe("true");
		fireEvent.click(header);
		await settle();
		// (The page draws again on a fold, so the section is read again rather than held.)
		const folded = screen.getByRole("region", { name: "Comments" });
		expect(
			within(folded).getByRole("button", { name: "Comments" }).getAttribute("aria-expanded"),
		).toBe("false");
		expect(within(folded).queryByText("ok")).toBeNull();
		fireEvent.click(
			within(screen.getByRole("navigation", { name: "Contents" })).getByRole("link", {
				name: "Comments",
			}),
		);
		expect(within(screen.getByRole("region", { name: "Comments" })).getByText("ok")).toBeTruthy();
	});
});

describe("a feature's true progress (45.19)", () => {
	/** The page with udl's progress row for 29 changed: its words, its bar and its forecast. */
	async function drawWith(row: Record<string, unknown>): Promise<void> {
		const answers: Record<string, unknown> = {
			...ANSWERS,
			orch_get_feature: {
				...(ANSWERS.orch_get_feature as Record<string, unknown>),
				totals: {
					points: row.points,
					points_merged: row.merged,
					points_ready: 0,
					tasks: row.tasks,
					tasks_merged: row.tasks_merged,
					unsized: row.unsized,
				},
			},
			orch_progress: {
				...(ANSWERS.orch_progress as Record<string, unknown>),
				features: [{ key: "29", title: "Screens", ...row }],
			},
		};
		const fake = fakeCtx((name) => answers[name] as never);
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();
	}

	/** The progress section's bar, as value out of max. */
	function bar(): { readonly value: number; readonly max: number } | null {
		const found = screen.queryByLabelText("29 merged");
		if (found === null) {
			return null;
		}
		const one = found as HTMLProgressElement;
		return { value: one.value, max: one.max };
	}

	it("draws its words and bar from the feature when the progress cannot be read", async () => {
		const answers: Record<string, unknown> = {
			...ANSWERS,
			orch_get_feature: {
				...(ANSWERS.orch_get_feature as Record<string, unknown>),
				totals: {
					points: 0,
					points_merged: 0,
					points_ready: 0,
					tasks: 3,
					tasks_merged: 0,
					unsized: 3,
				},
			},
		};
		const fake = fakeCtx((name) => {
			if (name === "orch_progress") {
				throw new Error("not allowed");
			}
			return answers[name] as never;
		});
		render(<FeaturePage ctx={fake.ctx} params={{ key: "29" }} path="features/$key" search={{}} />);
		await read();

		expect(screen.getByText("0 of 3 tasks")).toBeTruthy();
		expect(bar()).toEqual({ value: 0, max: 3 });
		expect(screen.queryByText(/no agent works/i)).toBeNull();
		expect(screen.queryByText("No tasks yet")).toBeNull();
	});

	it("says No tasks yet, with no bar and no forecast, when it has no tasks", async () => {
		await drawWith({
			points: 0,
			merged: 0,
			tasks: 0,
			tasks_merged: 0,
			unsized: 0,
			forecast: null,
		});

		expect(screen.getByText("No tasks yet")).toBeTruthy();
		expect(bar()).toBeNull();
		expect(screen.queryByText(/forecast/i)).toBeNull();
	});

	it("says the points and spans them when every task has a size", async () => {
		await drawWith({
			points: 40,
			merged: 12,
			tasks: 40,
			tasks_merged: 12,
			unsized: 0,
			forecast: { likely: "2026-12-01" },
		});

		expect(screen.getByText("12 of 40 points")).toBeTruthy();
		expect(bar()).toEqual({ value: 12, max: 40 });
		expect(screen.getByText("likely Dec 1, 2026")).toBeTruthy();
	});

	it("counts the tasks when none has a size, and says why there is no forecast", async () => {
		await drawWith({
			points: 0,
			merged: 0,
			tasks: 4,
			tasks_merged: 1,
			unsized: 4,
			forecast: null,
		});

		expect(screen.getByText("1 of 4 tasks")).toBeTruthy();
		expect(bar()).toEqual({ value: 1, max: 4 });
		expect(screen.getByText("No forecast: its tasks have no size yet")).toBeTruthy();
	});

	it("counts the tasks and how many have no size, and says they are not in the forecast", async () => {
		await drawWith({
			points: 5,
			merged: 3,
			tasks: 4,
			tasks_merged: 1,
			unsized: 3,
			forecast: { likely: "2026-12-01" },
		});

		expect(screen.getByText("1 of 4 tasks · 3 without a size")).toBeTruthy();
		expect(bar()).toEqual({ value: 1, max: 4 });
		expect(
			screen.getByText("likely Dec 1, 2026 · 3 tasks without a size are not in it"),
		).toBeTruthy();
	});

	it("says one task in the singular", async () => {
		await drawWith({
			points: 0,
			merged: 0,
			tasks: 1,
			tasks_merged: 0,
			unsized: 1,
			forecast: null,
		});

		expect(screen.getByText("0 of 1 task")).toBeTruthy();
		expect(bar()).toEqual({ value: 0, max: 1 });
		expect(screen.getByText("No forecast: its tasks have no size yet")).toBeTruthy();
	});

	it("says one unsized task is not in the forecast", async () => {
		await drawWith({
			points: 3,
			merged: 0,
			tasks: 2,
			tasks_merged: 0,
			unsized: 1,
			forecast: { likely: "2026-12-01" },
		});

		expect(screen.getByText("0 of 2 tasks · 1 without a size")).toBeTruthy();
		expect(
			screen.getByText("likely Dec 1, 2026 · 1 task without a size is not in it"),
		).toBeTruthy();
	});

	it("says no agent works on it when sized points are open and there is no forecast", async () => {
		await drawWith({
			points: 8,
			merged: 5,
			tasks: 2,
			tasks_merged: 1,
			unsized: 0,
			forecast: null,
		});

		expect(screen.getByText("5 of 8 points")).toBeTruthy();
		expect(screen.getByText("No forecast: no agent works on it yet")).toBeTruthy();
	});

	it("says nothing of a forecast when every task is merged", async () => {
		await drawWith({
			points: 9,
			merged: 9,
			tasks: 4,
			tasks_merged: 4,
			unsized: 0,
			forecast: null,
		});

		expect(screen.getByText("9 of 9 points")).toBeTruthy();
		expect(bar()).toEqual({ value: 9, max: 9 });
		expect(screen.queryByText(/forecast/i)).toBeNull();
	});

	it("shows the points from an older udl that sent no task counts, with no NaN or undefined", async () => {
		await drawWith({
			points: 13,
			merged: 5,
			forecast: { likely: "2026-12-01" },
		});

		expect(screen.getByText("5 of 13 points")).toBeTruthy();
		expect(bar()).toEqual({ value: 5, max: 13 });
		expect(screen.getByText("likely Dec 1, 2026")).toBeTruthy();
		expect(document.body.textContent).not.toContain("NaN");
		expect(document.body.textContent).not.toContain("undefined");
	});
});
