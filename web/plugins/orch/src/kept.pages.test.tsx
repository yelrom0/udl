import { render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { BoardPage } from "./board/board";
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
