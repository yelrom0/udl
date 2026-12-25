import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { createStore } from "zustand/vanilla";
import { useBoard } from "./hooks";
import { clearKept, keptCount, setKeptWorkspace } from "./stores/kept";
import { fakeCtx, settle } from "./testing/fake";

const ANSWERS: Record<string, unknown> = {
	orch_list_features: {
		project: "udl",
		features: [{ key: "29", title: "Screens", status: "active" }],
	},
	orch_list_tasks: {
		project: "udl",
		tasks: [{ key: "29.2", feature: "29", title: "The skeleton", state: "in_progress", size: "L" }],
	},
	orch_list_agents: { items: [] },
	orch_suggest: { project: "udl", suggestions: [] },
	orch_merge_list: { project: "udl", auto_merge: false, ready: [], coming: [], held: [], done: [] },
	orch_progress: { project: "udl", features: [], models: [] },
};

afterEach(() => {
	clearKept();
	setKeptWorkspace("default");
	window.history.replaceState({}, "", "/");
});

describe("pages kept while the tab is open", () => {
	it("opens a visited board at once, without reading, and reads behind it", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();

		const before = fake.calls.length;
		const second = renderHook(() => useBoard(fake.ctx, "udl"));
		// (The first draw has the task, before the new read has answered.)
		expect(second.result.current.tasks.map((one) => one.key)).toEqual(["29.2"]);
		await settle();
		expect(fake.calls.length).toBeGreaterThan(before);
		second.unmount();
	});

	it("an event while away leaves the kept board and does not read it", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();
		const before = fake.calls.length;

		fake.emit("orch.task.changed", { task: "29.2" });
		await settle();
		expect(fake.calls).toHaveLength(before);
		const second = renderHook(() => useBoard(fake.ctx, "udl"));
		expect(second.result.current.tasks).toHaveLength(1);
		second.unmount();
	});

	it("signing out and another person leave nothing of the last one behind", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const session = createStore(() => ({ state: "signed-in" }));
		const people = createStore(() => ({ viewer: "person" }));
		Object.assign(fake.ctx.stores, {
			session: {
				getState: () => session.getState(),
				subscribe: (listener: (state: { state: string }) => void) => session.subscribe(listener),
			},
			people: {
				getState: () => people.getState(),
				subscribe: (listener: (state: { viewer: string }) => void) => people.subscribe(listener),
			},
		});
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();
		expect(keptCount()).toBeGreaterThan(0);

		session.setState({ state: "signed-out" });
		expect(keptCount()).toBe(0);

		const again = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(again.result.current.tasks).toHaveLength(1));
		again.unmount();
		people.setState({ viewer: "key" });
		expect(keptCount()).toBe(0);
	});

	it("a workspace change leaves the last workspace's pages behind", async () => {
		window.history.replaceState({}, "", "/ui/w/a/board");
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();
		expect(keptCount()).toBeGreaterThan(0);

		window.history.replaceState({}, "", "/ui/w/b/board");
		const second = renderHook(() => useBoard(fake.ctx, "udl"));
		// (Nothing of a's board is drawn in b: the first draw is empty until b reads.)
		expect(second.result.current.tasks).toEqual([]);
		second.unmount();
	});
});
