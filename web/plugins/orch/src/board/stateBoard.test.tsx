import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { mergeListOf, type Task } from "../model";
import { fakeCtx, settle } from "../testing/fake";
import { BoardPage } from "./board";
import { carry } from "./drops";
import { StateBoard } from "./states";

const NOW = Date.parse("2026-12-24T00:00:00Z");

function task(over: Partial<Task> & Pick<Task, "key" | "title">): Task {
	return {
		project: "udl",
		feature: "29",
		state: "open",
		assignee: null,
		position: null,
		updated_at: new Date(NOW).toISOString(),
		size: null,
		tags: [],
		needs: [],
		spec: "",
		hold: null,
		blocked_on: null,
		repo: "",
		branch: "",
		worktree: "",
		task_kind: "build",
		...over,
	};
}

function drawn(
	tasks: readonly Task[],
	options: {
		readonly agents?: Parameters<typeof StateBoard>[0]["agents"];
		readonly merge?: ReturnType<typeof mergeListOf>;
		readonly answer?: (name: string, request: Record<string, unknown>) => unknown;
		readonly refresh?: () => Promise<void>;
	} = {},
) {
	const fake = fakeCtx((name, request) => {
		if (options.answer !== undefined) {
			return options.answer(name, request) as never;
		}
		return undefined as never;
	});
	const refresh = options.refresh ?? (async () => {});
	render(
		<StateBoard
			agents={options.agents ?? []}
			ctx={fake.ctx}
			merge={options.merge ?? mergeListOf(undefined)}
			project="udl"
			refresh={refresh}
			tasks={tasks}
		/>,
	);
	return fake;
}

describe("the board by state (45.1)", () => {
	beforeEach(() => {
		carry(null);
	});

	it("draws the six columns in reading order, with their count and points", () => {
		drawn([
			task({ key: "29.1", title: "One", state: "open", size: "S" }),
			task({
				key: "29.2",
				title: "Two",
				state: "queued",
				size: "M",
				assignee: "deepseek-a",
				position: 0,
			}),
			task({ key: "29.3", title: "Three", state: "in_progress", size: "L" }),
			task({ key: "29.4", title: "Four", state: "moved" }),
		]);

		const names = screen.getAllByRole("region").map((one) => one.getAttribute("aria-label"));
		expect(names).toEqual(["To do", "In progress", "Blocked", "Ready", "Merged", "Done"]);
		expect(
			within(screen.getByRole("region", { name: "To do" })).getByText("2 tasks · 4 points"),
		).toBeTruthy();
		expect(
			within(screen.getByRole("region", { name: "In progress" })).getByText("1 task · 5 points"),
		).toBeTruthy();
		expect(screen.queryByRole("article", { name: /29\.4/ })).toBeNull();
	});

	it("shows a queued card's agent and place, a blocked card's question link, and a ready card's pull", () => {
		drawn(
			[
				task({
					key: "29.1",
					title: "Queued",
					state: "queued",
					assignee: "deepseek-a",
					position: 2,
				}),
				task({ key: "29.2", title: "Blocked", state: "blocked", blocked_on: "Q-8" }),
				task({ key: "29.3", title: "Text", state: "blocked", blocked_on: "CI" }),
				task({ key: "29.4", title: "Ready", state: "ready" }),
				task({ key: "29.5", title: "Merged", state: "merged" }),
			],
			{
				merge: mergeListOf({
					project: "udl",
					ready: [
						{
							task: "29.4",
							feature: "29",
							title: "Ready",
							number: 80,
							url: "https://github.com/yelrom0/udl/pull/80",
							sha: "abc",
							state: "ready",
							blockers: [],
							merger: null,
						},
					],
					coming: [],
					held: [],
					done: [],
				}),
			},
		);

		const queued = screen.getByRole("article", { name: "29.1 Queued" });
		expect(within(queued).getByText("deepseek-a · place 3")).toBeTruthy();

		const blocked = screen.getByRole("article", { name: "29.2 Blocked" });
		expect(within(blocked).getByRole("link", { name: "Q-8" }).getAttribute("href")).toBe(
			"/ui/p/orch/questions/Q-8",
		);
		const text = screen.getByRole("article", { name: "29.3 Text" });
		expect(within(text).getByText("Waiting on CI")).toBeTruthy();
		expect(within(text).queryByRole("link", { name: /CI/ })).toBeNull();

		const ready = screen.getByRole("article", { name: "29.4 Ready" });
		expect(within(ready).getByRole("link", { name: /#80/ }).getAttribute("href")).toBe(
			"https://github.com/yelrom0/udl/pull/80",
		);
	});

	it("folds a column to a narrow strip that keeps its count and points", () => {
		drawn([task({ key: "29.1", title: "One", state: "in_progress", size: "M" })]);
		const column = screen.getByRole("region", { name: "In progress" });
		const fold = within(column).getByRole("button", { name: "In progress" });
		expect(fold.getAttribute("aria-expanded")).toBe("true");

		fireEvent.click(fold);

		expect(fold.getAttribute("aria-expanded")).toBe("false");
		expect(within(column).getByText("1 task · 3 points")).toBeTruthy();
		expect(within(column).queryByRole("article")).toBeNull();
	});

	it("shows only the last 14 days of Done, then Show older", () => {
		drawn([
			task({
				key: "29.1",
				title: "Recent",
				state: "done",
				updated_at: new Date(NOW - 2 * 24 * 60 * 60 * 1000).toISOString(),
			}),
			task({
				key: "29.2",
				title: "Old",
				state: "done",
				updated_at: new Date(NOW - 20 * 24 * 60 * 60 * 1000).toISOString(),
			}),
		]);

		const done = screen.getByRole("region", { name: "Done" });
		expect(within(done).getByRole("article", { name: "29.1 Recent" })).toBeTruthy();
		expect(within(done).queryByRole("article", { name: "29.2 Old" })).toBeNull();
		fireEvent.click(within(done).getByRole("button", { name: "Show older" }));
		expect(within(done).getByRole("article", { name: "29.2 Old" })).toBeTruthy();
	});

	it("draws 50 cards in a column, then Show more", () => {
		const many = Array.from({ length: 300 }, (_, at) =>
			task({ key: `29.${at + 1}`, title: `Task ${at + 1}`, state: "open" }),
		);
		drawn(many);
		const todo = screen.getByRole("region", { name: "To do" });
		expect(within(todo).getAllByRole("article")).toHaveLength(50);
		fireEvent.click(within(todo).getByRole("button", { name: "Show more" }));
		expect(within(todo).getAllByRole("article")).toHaveLength(100);
		// (No column starts folded.)
		for (const region of screen.getAllByRole("region")) {
			expect(
				within(region)
					.getByRole("button", { name: region.getAttribute("aria-label") ?? "" })
					.getAttribute("aria-expanded"),
			).toBe("true");
		}
	});

	it("moves a task by drag through orch_move_task, and keeps it in the target until the read", async () => {
		const fake = fakeCtx(() => undefined as never);
		let releaseCall: () => void = () => {};
		const call = new Promise<void>((done) => {
			releaseCall = done;
		});
		let releaseRefresh: () => void = () => {};
		const refreshWait = new Promise<void>((done) => {
			releaseRefresh = done;
		});
		const original = task({ key: "29.1", title: "One", state: "open", size: "M" });
		function Harness() {
			const [tasks, setTasks] = useState<readonly Task[]>([original]);
			return (
				<StateBoard
					ctx={{
						...fake.ctx,
						call: async (name, request) => {
							fake.calls.push({ name, request: request ?? {} });
							if (name === "orch_move_task") {
								await call;
							}
							return undefined as never;
						},
					}}
					merge={mergeListOf(undefined)}
					project="udl"
					refresh={async () => {
						await refreshWait;
						setTasks([{ ...original, state: "in_progress" }]);
					}}
					tasks={tasks}
				/>
			);
		}
		render(<Harness />);

		fireEvent.dragStart(screen.getByRole("article", { name: "29.1 One" }));
		fireEvent.drop(screen.getByRole("region", { name: "In progress" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_move_task")?.request).toEqual({
			key: "29.1",
			project: "udl",
			to: "in_progress",
		});
		// (Optimistically in the target while udl answers.)
		expect(
			within(screen.getByRole("region", { name: "In progress" })).getByRole("article", {
				name: "29.1 One",
			}),
		).toBeTruthy();
		expect(
			within(screen.getByRole("region", { name: "To do" })).queryByRole("article", {
				name: "29.1 One",
			}),
		).toBeNull();

		releaseCall();
		await settle();
		// (Still there after udl's answer, until the board has been read again.)
		expect(
			within(screen.getByRole("region", { name: "In progress" })).getByRole("article", {
				name: "29.1 One",
			}),
		).toBeTruthy();

		releaseRefresh();
		await settle();
		expect(
			within(screen.getByRole("region", { name: "In progress" })).getByRole("article", {
				name: "29.1 One",
			}),
		).toBeTruthy();
	});

	it("moves a queued task dropped on To do through orch_unassign, and moves other tasks through orch_move_task", async () => {
		const fake = drawn([
			task({ key: "29.1", title: "Queued", state: "queued", assignee: "deepseek-a" }),
			task({ key: "29.2", title: "Working", state: "in_progress", assignee: "deepseek-a" }),
		]);

		fireEvent.dragStart(screen.getByRole("article", { name: "29.1 Queued" }));
		fireEvent.drop(screen.getByRole("region", { name: "To do" }));
		await settle();
		expect(fake.calls.find((one) => one.name === "orch_unassign")?.request).toEqual({
			key: "29.1",
			project: "udl",
		});

		fireEvent.dragStart(screen.getByRole("article", { name: "29.2 Working" }));
		fireEvent.drop(screen.getByRole("region", { name: "To do" }));
		await settle();
		expect(fake.calls.filter((one) => one.name === "orch_move_task").at(-1)?.request).toEqual({
			key: "29.2",
			project: "udl",
			to: "open",
		});
	});

	it("moves from the card's Move to… menu, the keyboard's path", async () => {
		const fake = drawn([task({ key: "29.1", title: "One", state: "open" })]);
		const card = screen.getByRole("article", { name: "29.1 One" });
		fireEvent.click(within(card).getByRole("button", { name: "Move to…" }));
		expect(within(card).queryByRole("menuitem", { name: "To do" })).toBeNull();
		fireEvent.click(within(card).getByRole("menuitem", { name: "In progress" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_move_task")?.request).toEqual({
			key: "29.1",
			project: "udl",
			to: "in_progress",
		});
	});

	it("assigns from the card's Assign to… menu", async () => {
		const fake = drawn([task({ key: "29.1", title: "One", state: "open" })], {
			agents: [
				{
					name: "deepseek-a",
					title: "Builder",
					role: "builder",
					status: "idle",
					model: "deepseek",
					queue: [],
					reports: [],
				},
			],
		});
		const card = screen.getByRole("article", { name: "29.1 One" });
		fireEvent.click(within(card).getByRole("button", { name: "Assign to…" }));
		fireEvent.click(within(card).getByRole("menuitem", { name: "deepseek-a" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_assign")?.request).toEqual({
			key: "29.1",
			agent: "deepseek-a",
			project: "udl",
		});
	});

	it("asks for nothing when a task is dropped on its own state's column", async () => {
		const fake = drawn([task({ key: "29.1", title: "One", state: "open" })]);
		fireEvent.dragStart(screen.getByRole("article", { name: "29.1 One" }));
		fireEvent.drop(screen.getByRole("region", { name: "To do" }));
		await settle();
		expect(fake.calls).toEqual([]);
	});

	it("puts a refused card back and says why in place", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_move_task") {
				throw new Error("29.1 cannot move from 'open' to 'done'");
			}
			return undefined as never;
		});
		render(
			<StateBoard
				ctx={fake.ctx}
				merge={mergeListOf(undefined)}
				project="udl"
				refresh={async () => {}}
				tasks={[task({ key: "29.1", title: "One", state: "open" })]}
			/>,
		);
		fireEvent.dragStart(screen.getByRole("article", { name: "29.1 One" }));
		fireEvent.drop(screen.getByRole("region", { name: "Done" }));
		await waitFor(() => {
			expect(
				within(screen.getByRole("article", { name: "29.1 One" })).getByRole("alert").textContent,
			).toBe("29.1 cannot move from 'open' to 'done'");
		});
		expect(fake.toasts).toEqual([
			{ message: "29.1 cannot move from 'open' to 'done'", kind: "error" },
		]);
		expect(
			within(screen.getByRole("region", { name: "To do" })).getByRole("article", {
				name: "29.1 One",
			}),
		).toBeTruthy();
	});

	it("offers a column picker on a phone", () => {
		drawn([task({ key: "29.1", title: "One", state: "open" })]);
		const picker = screen.getByRole("combobox", { name: "Column" });
		expect(Array.from((picker as HTMLSelectElement).options).map((one) => one.textContent)).toEqual(
			["To do", "In progress", "Blocked", "Ready", "Merged", "Done"],
		);
	});
});

describe("the board page's state view (45.1)", () => {
	it("draws the state board when the URL says view=states, and filters its tasks", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_tasks") {
				return {
					project: "udl",
					tasks: [
						task({ key: "29.1", title: "One", state: "open" }),
						task({ key: "29.2", title: "Two", state: "in_progress" }),
					],
				} as never;
			}
			if (name === "orch_list_features") {
				return { project: "udl", features: [] };
			}
			if (name === "orch_list_agents") {
				return { items: [] };
			}
			if (name === "orch_suggest") {
				return { project: "udl", suggestions: [] };
			}
			return null;
		});
		render(
			<BoardPage
				ctx={fake.ctx}
				params={{}}
				path="board"
				search={{ view: "states", states: "in_progress" }}
			/>,
		);
		await waitFor(() => {
			expect(screen.getByRole("region", { name: "In progress" })).toBeTruthy();
		});
		expect(screen.queryByRole("region", { name: "Features" })).toBeNull();
		expect(screen.getByRole("article", { name: "29.2 Two" })).toBeTruthy();
		expect(screen.queryByRole("article", { name: "29.1 One" })).toBeNull();
		expect(screen.getByRole("button", { name: "By state" }).getAttribute("aria-pressed")).toBe(
			"true",
		);
	});
});
