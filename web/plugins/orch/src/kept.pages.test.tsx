import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { createStore } from "zustand/vanilla";
import { BoardPage } from "./board/board";
import { InboxPage } from "./inbox/inbox";
import { ModelActivity } from "./modelActivity";
import { clearKept, keptCount } from "./stores/kept";
import { TaskPage } from "./task/task";
import { fakeCtx } from "./testing/fake";

const TASK = {
	key: "29.2",
	feature: "29",
	title: "The UI plugin's skeleton",
	state: "ready",
	spec: "",
	size: "L",
	needs: [],
	assignee: "",
	repo: "",
	branch: "",
};

const ANSWERS: Record<string, unknown> = {
	orch_list_projects: { projects: [{ name: "udl", title: "UDL" }] },
	orch_list_features: {
		project: "udl",
		features: [{ key: "29", title: "Screens", status: "active" }],
	},
	orch_list_tasks: { project: "udl", tasks: [TASK] },
	orch_list_agents: { items: [] },
	orch_suggest: { project: "udl", suggestions: [] },
	orch_merge_list: { project: "udl", auto_merge: false, ready: [], coming: [], held: [], done: [] },
	orch_progress: { project: "udl", features: [], models: [] },
	orch_get_task: {
		feature: { key: "29", project: "udl", title: "Screens", status: "active" },
		task: TASK,
		links: [],
		notes: [],
		questions: [],
	},
	orch_estimate: { size: "L", estimate: "PT4H", worked: "PT0H" },
	orch_readiness: {
		ready: true,
		held: false,
		blockers: [],
		pending: [],
		open_items: [],
		waited: 0,
	},
};

function props(
	ctx: ReturnType<typeof fakeCtx>["ctx"],
	path: string,
	params: Record<string, string> = {},
) {
	return { ctx, path, params, search: {} };
}

afterEach(() => {
	clearKept();
});

describe("a page kept across visits", () => {
	it("Board → a task → Board draws the board at once, without Reading", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const first = render(<BoardPage {...props(fake.ctx, "board")} />);
		await waitFor(() => expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy());
		first.unmount();

		const task = render(<TaskPage {...props(fake.ctx, "tasks/29.2", { key: "29.2" })} />);
		await waitFor(() =>
			expect(screen.getAllByText("The UI plugin's skeleton").length).toBeGreaterThan(0),
		);
		task.unmount();

		// (Hold the board's own calls back: the kept tasks must still be in the first render.)
		const real = fake.ctx.call;
		fake.ctx.call = async (name, request) =>
			name === "orch_list_projects" ? real(name, request) : new Promise(() => {});
		const second = render(<BoardPage {...props(fake.ctx, "board")} />);
		expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy();
		expect(screen.queryByText("Reading the board…")).toBeNull();
		second.unmount();
	});

	it("Inbox → Board → Inbox draws the kept inbox at once, without Reading", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const first = render(<InboxPage {...props(fake.ctx, "inbox")} />);
		await waitFor(() =>
			expect(
				screen.getByText(
					"What needs you: questions, PRs ready to merge, and things only a person can do.",
				),
			).toBeTruthy(),
		);
		first.unmount();

		const board = render(<BoardPage {...props(fake.ctx, "board")} />);
		await waitFor(() => expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy());
		board.unmount();

		const real = fake.ctx.call;
		fake.ctx.call = async (name, request) =>
			name === "orch_list_projects" ? real(name, request) : new Promise(() => {});
		const second = render(<InboxPage {...props(fake.ctx, "inbox")} />);
		expect(
			screen.getByText(
				"What needs you: questions, PRs ready to merge, and things only a person can do.",
			),
		).toBeTruthy();
		expect(screen.queryByText("Reading what waits on a person…")).toBeNull();
		second.unmount();
	});

	it("a model's page is kept: Board → model → Board draws it at once, without Reading", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_model_activity"
				? {
						now: [],
						recent: [
							{
								kind: "task",
								title: "The UI plugin's skeleton",
								project: "udl",
								key: "29.2",
								agent: "",
								state: "done",
								start: "2026-12-26T10:00:00Z",
								end: "2026-12-26T10:05:00Z",
								turns: 1,
								tokens: 10,
								cost: 0,
							},
						],
						total: 1,
					}
				: (ANSWERS[name] as never),
		);
		const page = (ctx: typeof fake.ctx) => (
			<ModelActivity
				ctx={ctx}
				provider="openrouter"
				name="deepseek/deepseek-v4.1"
				kind=""
				project=""
				onFilter={() => {}}
			/>
		);
		const first = render(page(fake.ctx));
		await waitFor(() => expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy());
		first.unmount();
		const real = fake.ctx.call;
		fake.ctx.call = async (name, request) =>
			name === "orch_list_projects" ? real(name, request) : new Promise(() => {});
		const second = render(page(fake.ctx));
		expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy();
		expect(screen.queryByText("Reading what it worked on…")).toBeNull();
		second.unmount();
	});

	it("two tabs keep their own, and an event reaches both", async () => {
		const one = fakeCtx((name) => ANSWERS[name] as never);
		const two = fakeCtx((name) => ANSWERS[name] as never);
		const first = render(<BoardPage {...props(one.ctx, "board")} />);
		const second = render(<BoardPage {...props(two.ctx, "board")} />);
		await waitFor(() => expect(screen.getAllByText("The UI plugin's skeleton")).toHaveLength(2));
		const beforeTwo = two.calls.filter((one) => one.name === "orch_list_tasks").length;

		// (An event published in one tab is published to the other too by its own connection.)
		one.emit("orch.task.changed", { task: "29.2" });
		two.emit("orch.task.changed", { task: "29.2" });
		await waitFor(() =>
			expect(two.calls.filter((one) => one.name === "orch_list_tasks").length).toBeGreaterThan(
				beforeTwo,
			),
		);
		first.unmount();
		second.unmount();
	});

	it("signing out clears what was kept, on the page itself", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const person = createStore(() => ({ id: "alice" as string | null }));
		Object.assign(fake.ctx.stores, {
			person: {
				getState: () => person.getState(),
				subscribe: (listener: (state: { id: string | null }) => void) => person.subscribe(listener),
			},
		});
		const view = render(<BoardPage {...props(fake.ctx, "board")} />);
		await waitFor(() => expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy());
		expect(keptCount()).toBeGreaterThan(0);
		person.setState({ id: null });
		expect(keptCount()).toBe(0);
		view.unmount();
	});

	it("a slow merge list does not hold the tasks, and its place has room", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_merge_list" || name === "orch_suggest"
				? (new Promise(() => {}) as never)
				: (ANSWERS[name] as never),
		);
		render(<BoardPage {...props(fake.ctx, "board")} />);
		await waitFor(() => expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy());
		// (The placeholders keep their room while the slower parts are on their way.)
		expect(screen.getByLabelText("Reading the suggestions")).toBeTruthy();
	});

	it("signing out leaves nothing behind for the next person", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const view = render(<BoardPage {...props(fake.ctx, "board")} />);
		await waitFor(() => expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy());
		view.unmount();
		expect(keptCount()).toBeGreaterThan(0);

		window.history.replaceState({}, "", "/ui/w/other/board");
		const held = fakeCtx(() => new Promise(() => {}));
		const next = render(<BoardPage {...props(held.ctx, "board")} />);
		expect(screen.queryByText("The UI plugin's skeleton")).toBeNull();
		next.unmount();
	});
});
