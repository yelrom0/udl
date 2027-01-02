import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { createStore } from "zustand/vanilla";
import { useBoard, useQuestions } from "./hooks";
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

	it("opens the visited questions at once, and reads behind them", async () => {
		const asked = { key: "Q-1", project: "udl", title: "Which theme?", state: "open" };
		const fake = fakeCtx(() => ({ project: "udl", questions: [asked] }));
		const first = renderHook(() => useQuestions(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.questions).toHaveLength(1));
		first.unmount();

		const before = fake.calls.length;
		const second = renderHook(() => useQuestions(fake.ctx, "udl"));
		expect(second.result.current.questions?.map((one) => one.key)).toEqual(["Q-1"]);
		await settle();
		expect(fake.calls.length).toBe(before + 1);
		second.unmount();

		const other = renderHook(() => useQuestions(fake.ctx, "other"));
		expect(other.result.current.questions).toBeNull();
		other.unmount();
	});

	it("an event while away leaves the kept board and does not read it", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const first = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(first.result.current.tasks).toHaveLength(1));
		first.unmount();
		const before = fake.calls.length;

		fake.emitChange("orch_task", "feature:udl/29");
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

		const refused = Object.assign(new Error("any words"), {
			status: 403,
			info: { code: "not_allowed", message: "any words" },
		});
		fake.ctx.call = async () => {
			throw refused;
		};
		const third = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(third.result.current.error).toBe("any words"));
		expect(third.result.current.tasks).toEqual([]);
		expect(third.result.current.features).toEqual([]);
		third.unmount();
	});

	it("one refused part says so in its place and keeps the rest, in both orders", async () => {
		for (const holdMerge of [true, false]) {
			const fake = fakeCtx((name) => {
				if (name === "orch_merge_list") {
					throw Object.assign(new Error("no merge list"), {
						status: 403,
						info: { code: "not_allowed", message: "no merge list" },
					});
				}
				return ANSWERS[name] as never;
			});
			if (holdMerge) {
				// (Let merge refuse first by delaying the others.)
				const real = fake.ctx.call;
				fake.ctx.call = async (name, request) => {
					if (name !== "orch_merge_list") {
						await settle();
					}
					return real(name, request);
				};
			}
			const view = renderHook(() => useBoard(fake.ctx, "udl"));
			await waitFor(() => expect(view.result.current.arrived.merge).toBe(true));
			await waitFor(() => expect(view.result.current.tasks).toHaveLength(1));
			expect(view.result.current.tasks.map((one) => one.key)).toEqual(["29.2"]);
			expect(view.result.current.features).toHaveLength(1);
			expect(view.result.current.partErrors.merge).toBe("no merge list");
			view.unmount();
		}
	});

	it("access given back while the page is open makes the board kept again", async () => {
		let refuse = true;
		const fake = fakeCtx((name) => {
			if (name === "orch_list_features" && refuse) {
				throw Object.assign(new Error("no"), {
					status: 403,
					info: { code: "not_allowed", message: "no" },
				});
			}
			return ANSWERS[name] as never;
		});
		const view = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(view.result.current.error).toBe("no"));
		expect(view.result.current.refused).toBe(true);
		refuse = false;
		await view.result.current.refresh();
		await waitFor(() => expect(view.result.current.features).toHaveLength(1));
		expect(view.result.current.refused).toBe(false);
		view.unmount();
	});

	it("a refused board stays empty when another part answers later, and a new read brings it back", async () => {
		for (const refusedPart of ["features", "tasks"] as const) {
			let refuse = true;
			const fake = fakeCtx((name) => ANSWERS[name] as never);
			const real = fake.ctx.call;
			fake.ctx.call = async (call, request) => {
				if (refuse && call === `orch_list_${refusedPart}`) {
					throw Object.assign(new Error("no"), {
						status: 403,
						info: { code: "not_allowed", message: "no" },
					});
				}
				if (refuse && call !== `orch_list_${refusedPart}`) {
					// (The refused part is heard first; the rest answer after it.)
					await settle();
				}
				return real(call, request);
			};
			const view = renderHook(() => useBoard(fake.ctx, "udl"));
			await waitFor(() => expect(view.result.current.error).toBe("no"));
			await settle();
			expect(view.result.current.refused).toBe(true);
			expect(view.result.current.features).toEqual([]);
			expect(view.result.current.tasks).toEqual([]);
			expect(view.result.current.agents).toEqual([]);
			refuse = false;
			await view.result.current.refresh();
			await waitFor(() => expect(view.result.current.tasks).toHaveLength(1));
			expect(view.result.current.refused).toBe(false);
			expect(view.result.current.features).toHaveLength(1);
			view.unmount();
		}
	});

	it("keeps the refusal's message when another part fails with a network error afterwards", async () => {
		for (const failedPart of ["agents", "features"] as const) {
			const refuse = true;
			const fake = fakeCtx((name) => ANSWERS[name] as never);
			const real = fake.ctx.call;
			fake.ctx.call = async (call, request) => {
				if (refuse && call === "orch_list_tasks") {
					throw Object.assign(new Error("no"), {
						status: 403,
						info: { code: "not_allowed", message: "no" },
					});
				}
				if (refuse && call === `orch_list_${failedPart}`) {
					// (The refused part is heard first; the network failure comes after it.)
					await settle();
					throw new Error("the network is down");
				}
				return real(call, request);
			};
			const view = renderHook(() => useBoard(fake.ctx, "udl"));
			await waitFor(() => expect(view.result.current.refused).toBe(true));
			await waitFor(() => expect(view.result.current.arrived[failedPart]).toBe(true));
			expect(view.result.current.error).toBe("no");
			view.unmount();
		}
	});

	it("begins with the project it was asked for when the features fail", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_features") {
				throw new Error("the network is down");
			}
			if (name === "orch_assign") {
				return { project: String(request.project) };
			}
			return ANSWERS[name] as never;
		});
		const view = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(view.result.current.error).toContain("the network is down"));
		expect(view.result.current.project).toBe("udl");
		const { assigned } = await import("./board/drops");
		await assigned(
			fake.ctx,
			"29.2",
			"deepseek-a",
			view.result.current.project,
			view.result.current.refresh,
		);
		const call = fake.calls.find((one) => one.name === "orch_assign");
		expect(call?.request.project).toBe("udl");
		view.unmount();
	});

	it("tells a refusal by its status alone, whatever class threw it", async () => {
		const { isRefusal } = await import("./json");
		class ForeignError extends Error {
			status: number;
			info: { code: string; message: string };
			constructor(status: number, code: string) {
				super("words");
				this.status = status;
				this.info = { code, message: "words" };
			}
		}
		expect(isRefusal(new ForeignError(403, "not_allowed"))).toBe(true);
		expect(isRefusal(new ForeignError(404, "does_not_exist"))).toBe(true);
		expect(isRefusal(new ForeignError(401, "unauthorized"))).toBe(true);
		expect(isRefusal(new Error("connection refused"))).toBe(false);
		expect(isRefusal("refused")).toBe(false);
		expect(isRefusal(null)).toBe(false);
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
