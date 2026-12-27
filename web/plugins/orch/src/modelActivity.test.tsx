import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { JsonValue } from "@udl/ui-sdk";
import { describe, expect, it, vi } from "vitest";
import { ModelActivity, ModelsInUse } from "./modelActivity";
import { modelActivityStore } from "./stores/modelActivity";
import { fakeCtx } from "./testing/fake";

const ROW = {
	kind: "task",
	title: "The UI plugin's skeleton",
	project: "udl",
	key: "29.2",
	agent: "alice",
	state: "working",
	start: "2026-12-26T10:00:00Z",
	end: "2026-12-26T10:05:00Z",
	turns: 3,
	tokens: 1200,
	cost: 0.12,
};

function deferred<T>() {
	let resolve!: (value: T) => void;
	let reject!: (reason: unknown) => void;
	const promise = new Promise<T>((yes, no) => {
		resolve = yes;
		reject = no;
	});
	return { promise, resolve, reject };
}

function props(ctx: ReturnType<typeof fakeCtx>["ctx"], over: Record<string, unknown> = {}) {
	return {
		ctx,
		provider: "openrouter",
		name: "deepseek/deepseek-v4.1",
		kind: "",
		project: "",
		onFilter: () => {},
		...over,
	};
}

describe("a model's activity page", () => {
	it("a model without anything says so in both parts", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: { now: [], recent: [], total: 0 },
		);
		render(<ModelActivity {...props(fake.ctx)} />);
		await waitFor(() =>
			expect(screen.getByText("Nothing is running on this model now.")).toBeTruthy(),
		);
		expect(screen.getByText("It has not worked on anything yet.")).toBeTruthy();
	});

	it("says nothing is running or worked on only after the answer", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			return new Promise<never>(() => {});
		});
		render(<ModelActivity {...props(fake.ctx)} />);
		expect(screen.queryByText("Nothing is running on this model now.")).toBeNull();
		expect(screen.queryByText("It has not worked on anything yet.")).toBeNull();
	});

	it("does not say nothing is running or worked on beside a failed read", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			throw new Error("the orchestrator is not installed");
		});
		render(<ModelActivity {...props(fake.ctx)} />);
		expect(await screen.findByText("the orchestrator is not installed")).toBeTruthy();
		expect(screen.queryByText("Nothing is running on this model now.")).toBeNull();
		expect(screen.queryByText("It has not worked on anything yet.")).toBeNull();
	});

	it("shows the rows with tokens and cost, and offers comment answers in the menu", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: {
						now: [ROW],
						recent: [ROW, { ...ROW, kind: "chat", key: "chat-1", title: "Chat one" }],
						total: 2,
					},
		);
		render(<ModelActivity {...props(fake.ctx)} />);
		await waitFor(() => expect(screen.getAllByText("The UI plugin's skeleton").length).toBe(2));
		expect(screen.getByText("Chat one")).toBeTruthy();
		expect(screen.getAllByText("1,200 tokens").length).toBeGreaterThan(0);
		expect(screen.getAllByText("$0.12").length).toBeGreaterThan(0);
		const kind = screen.getByLabelText("Kind") as HTMLSelectElement;
		expect([...kind.options].map((one) => one.value)).toEqual(["", "task", "chat", "comment"]);
	});

	it("the second page asks for offset 50 and a filter in the address is sent", async () => {
		const calls: Record<string, unknown>[] = [];
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			calls.push(request);
			const offset = typeof request.offset === "number" ? request.offset : 0;
			return {
				now: [],
				recent: [{ ...ROW, key: `task-${offset}`, title: `Page ${offset}` }],
				total: 120,
			};
		});
		render(<ModelActivity {...props(fake.ctx, { kind: "task", project: "udl" })} />);
		await waitFor(() => expect(screen.getByText("Page 0")).toBeTruthy());
		expect(calls[0]).toMatchObject({
			provider: "openrouter",
			model: "deepseek/deepseek-v4.1",
			kind: "task",
			project: "udl",
			offset: 0,
		});
		fireEvent.click(screen.getByRole("button", { name: "Next" }));
		await waitFor(() => expect(screen.getByText("Page 50")).toBeTruthy());
		expect(calls[1]).toMatchObject({ offset: 50 });
	});

	it("a changed filter starts again at the first page", async () => {
		const calls: Record<string, unknown>[] = [];
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			calls.push(request);
			const offset = typeof request.offset === "number" ? request.offset : 0;
			return {
				now: [],
				recent: [{ ...ROW, key: `task-${offset}`, title: `Page ${offset}` }],
				total: 120,
			};
		});
		const view = render(<ModelActivity {...props(fake.ctx)} />);
		await waitFor(() => expect(screen.getByText("Page 0")).toBeTruthy());
		fireEvent.click(screen.getByRole("button", { name: "Next" }));
		await waitFor(() => expect(screen.getByText("Page 50")).toBeTruthy());
		view.rerender(<ModelActivity {...props(fake.ctx, { kind: "task" })} />);
		await waitFor(() => expect(calls[calls.length - 1]).toMatchObject({ kind: "task", offset: 0 }));
		fireEvent.click(screen.getByRole("button", { name: "Next" }));
		await waitFor(() =>
			expect(calls[calls.length - 1]).toMatchObject({ kind: "task", offset: 50 }),
		);
	});

	it("shows every kind, a row with no key or end, and a chat with no title", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: {
						now: [],
						recent: [
							{
								...ROW,
								kind: "comment",
								key: "",
								title: "A comment",
								project: "",
								agent: "",
								end: "",
								turns: 1,
								tokens: 0,
								cost: null,
							},
							{ ...ROW, kind: "other", key: "29.9", title: "Other kind", end: "" },
							{ ...ROW, kind: "chat", key: "chat-9", title: "", end: "" },
						],
						total: 3,
					},
		);
		render(<ModelActivity {...props(fake.ctx)} />);
		await waitFor(() => expect(screen.getByText("A comment")).toBeTruthy());
		expect(screen.getByText("Comment")).toBeTruthy();
		expect(screen.getByText("Other kind")).toBeTruthy();
		expect(screen.getByText("other")).toBeTruthy();
		expect(screen.getByText("chat-9")).toBeTruthy();
		expect(screen.getByText("1 call")).toBeTruthy();
	});
});

describe("a model page's reads", () => {
	it("ignores runner and chat stream events and reads at most once in a few seconds", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx(() => ({ now: [], recent: [], total: 0 }));
			const store = modelActivityStore(fake.ctx, "openrouter", "m", "", "", 0);
			const reads = () => fake.calls.filter((one) => one.name === "orch_model_activity").length;
			await vi.advanceTimersByTimeAsync(0);
			expect(reads()).toBe(1);

			fake.emit("orch.session.event", {});
			fake.emit("orch.chat.event", {});
			await vi.advanceTimersByTimeAsync(0);
			expect(reads()).toBe(1);

			fake.emit("orch.session.started", {});
			await vi.advanceTimersByTimeAsync(3000);
			expect(reads()).toBe(2);

			fake.emit("orch.session.ended", {});
			fake.emit("orch.chat.answered", {});
			await vi.advanceTimersByTimeAsync(0);
			expect(reads()).toBe(2);
			await vi.advanceTimersByTimeAsync(3000);
			expect(reads()).toBe(3);

			fake.emit("orch.mention.changed", {});
			await vi.advanceTimersByTimeAsync(3000);
			expect(reads()).toBe(4);
			store.stop();
		} finally {
			vi.useRealTimers();
		}
	});

	it("refresh clears a waiting timer and reads again; stop clears it too", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx(() => ({ now: [], recent: [], total: 0 }));
			const store = modelActivityStore(fake.ctx, "", "m", "", "", 0);
			const reads = () => fake.calls.filter((one) => one.name === "orch_model_activity").length;
			await vi.advanceTimersByTimeAsync(0);
			expect(reads()).toBe(1);
			expect(fake.calls[0]?.request).not.toHaveProperty("provider");
			fake.emit("orch.session.started", {});
			const refreshing = store.refresh();
			await vi.advanceTimersByTimeAsync(2000);
			await refreshing;
			expect(reads()).toBe(2);
			fake.emit("orch.session.ended", {});
			store.stop();
			await vi.advanceTimersByTimeAsync(5000);
			expect(reads()).toBe(2);
		} finally {
			vi.useRealTimers();
		}
	});

	it("shows a string cost and a refusal, and ignores an answer after stop", async () => {
		const pending = deferred<Record<string, JsonValue>>();
		const fake = fakeCtx(() => pending.promise);
		const store = modelActivityStore(fake.ctx, "openrouter", "m", "", "", 0);
		await vi.waitFor(() => expect(fake.calls.length).toBe(1));
		store.stop();
		pending.resolve({ now: [], recent: [], total: 0 });
		await Promise.resolve();
		expect(store.store.getState().loaded).toBe(false);

		const refusing = fakeCtx(() => {
			throw Object.assign(new Error("not allowed"), { status: 403 });
		});
		const refused = modelActivityStore(refusing.ctx, "openrouter", "m", "", "", 0);
		await vi.waitFor(() => expect(refused.store.getState().loaded).toBe(true));
		expect(refused.store.getState().refused).toBe(true);
		refused.stop();

		const withCost = fakeCtx(() => ({
			now: [],
			recent: [{ ...ROW, cost: "1.5" }],
			total: 1,
		}));
		const loaded = modelActivityStore(withCost.ctx, "openrouter", "m", "", "", 0);
		await vi.waitFor(() => expect(loaded.store.getState().loaded).toBe(true));
		expect(loaded.store.getState().recent[0]?.cost).toBe(1.5);
		loaded.stop();
	});
});

describe("the models in use table", () => {
	it("links each model through the address function and shows running and last used", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_models_in_use"
				? {
						models: [
							{
								provider: "openrouter",
								name: "a:b@c d/e",
								running: 2,
								last_used: "2026-12-26T10:00:00Z",
							},
						],
					}
				: null,
		);
		render(
			<ModelsInUse
				ctx={fake.ctx}
				modelHref={(provider, name) => `/ui/ai/models/${provider}/${name.split("/").join("/")}`}
			/>,
		);
		const link = await screen.findByRole("link", { name: "a:b@c d/e" });
		expect(link.getAttribute("href")).toBe("/ui/ai/models/openrouter/a:b@c d/e");
		expect(screen.getByText("2")).toBeTruthy();
	});

	it("a failed read says so in its own place", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_models_in_use") {
				throw new Error("the orchestrator is not installed");
			}
			return null;
		});
		render(<ModelsInUse ctx={fake.ctx} modelHref={() => "#"} />);
		expect(await screen.findByText("the orchestrator is not installed")).toBeTruthy();
	});

	it("says reading first, and a model with no last use shows a dash", async () => {
		const pending = deferred<{
			models: { provider: string; name: string; running: number; last_used: string }[];
		}>();
		const fake = fakeCtx((name) => (name === "orch_models_in_use" ? pending.promise : null));
		render(<ModelsInUse ctx={fake.ctx} modelHref={() => "#"} />);
		expect(await screen.findByText("Reading the models in use…")).toBeTruthy();
		pending.resolve({
			models: [{ provider: "openrouter", name: "m", running: 0, last_used: "" }],
		});
		expect(await screen.findByRole("link", { name: "m" })).toBeTruthy();
		expect(screen.getByText("–")).toBeTruthy();
	});

	it("a read that finishes after unmount changes nothing", async () => {
		const pending = deferred<{ models: never[] }>();
		const fake = fakeCtx((name) => (name === "orch_models_in_use" ? pending.promise : null));
		const view = render(<ModelsInUse ctx={fake.ctx} modelHref={() => "#"} />);
		view.unmount();
		pending.resolve({ models: [] });
		await Promise.resolve();
		await Promise.resolve();
	});

	it("a failed read after unmount changes nothing", async () => {
		const pending = deferred<{ models: never[] }>();
		const fake = fakeCtx((name) => (name === "orch_models_in_use" ? pending.promise : null));
		const view = render(<ModelsInUse ctx={fake.ctx} modelHref={() => "#"} />);
		view.unmount();
		pending.reject(new Error("gone"));
		await Promise.resolve();
		await Promise.resolve();
	});
});
