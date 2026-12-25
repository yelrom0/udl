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
		const person = createStore(() => ({ id: "alice" as string | null }));
		Object.assign(fake.ctx.stores, {
			person: {
				getState: () => person.getState(),
				subscribe: (listener: (state: { id: string | null }) => void) => person.subscribe(listener),
			},
		});
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();
		expect(keptCount()).toBeGreaterThan(0);

		person.setState({ id: null });
		expect(keptCount()).toBe(0);

		const again = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(again.result.current.tasks).toHaveLength(1));
		again.unmount();
		person.setState({ id: "bob" });
		expect(keptCount()).toBe(0);

		const third = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(third.result.current.tasks).toHaveLength(1));
		third.unmount();
		person.setState({ id: "carol" });
		expect(keptCount()).toBe(0);
	});

	it("keeps the kept tasks while the new features answer before the new tasks", async () => {
		let holdTasks = false;
		let release = (): void => {};
		const fake = fakeCtx((name) => {
			if (name === "orch_list_tasks" && holdTasks) {
				return new Promise((resolve) => {
					release = () => resolve(ANSWERS.orch_list_tasks as never);
				});
			}
			return ANSWERS[name] as never;
		});
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();
		holdTasks = true;
		const second = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(second.result.current.arrived.features).toBe(true));
		expect(second.result.current.tasks.map((one) => one.key)).toEqual(["29.2"]);
		release?.();
		second.unmount();
	});

	it("keeps the page on a network failure and empties it on a 403, showing the refusal", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();

		fake.ctx.call = async () => {
			throw new Error("connection refused");
		};
		const second = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(second.result.current.error).toContain("connection refused"));
		expect(second.result.current.tasks.map((one) => one.key)).toEqual(["29.2"]);
		second.unmount();

		const refused = Object.assign(new Error("any words"), { status: 403 });
		fake.ctx.call = async () => {
			throw refused;
		};
		const third = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(third.result.current.error).toBe("any words"));
		expect(third.result.current.tasks).toEqual([]);
		expect(third.result.current.features).toEqual([]);
		third.unmount();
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
