import { renderHook, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import {
	useAgents,
	useBoard,
	useInbox,
	useProgress,
	useQuestions,
	useToDo,
	warmPage,
} from "./hooks";
import { clearKept, keptCount, setKeptWorkspace } from "./stores/kept";
import { fakeCtx, settle } from "./testing/fake";

const ANSWERS: Record<string, unknown> = {
	orch_list_features: { project: "udl", features: [] },
	orch_list_tasks: { project: "udl", tasks: [] },
	orch_list_agents: { items: [] },
	orch_usage: { items: [] },
	orch_suggest: { project: "udl", suggestions: [] },
	orch_merge_list: { project: "udl", auto_merge: false, ready: [], coming: [], held: [], done: [] },
	orch_progress: { project: "udl", features: [], models: [] },
	orch_inbox: { project: "udl" },
	orch_list_questions: { project: "udl", questions: [] },
};

afterEach(() => {
	clearKept();
	setKeptWorkspace("default");
	window.history.replaceState({}, "", "/");
});

type Hook = (ctx: ReturnType<typeof fakeCtx>["ctx"]) => unknown;

const cases: { name: string; to: string; hook: Hook }[] = [
	{ name: "board", to: "/p/orch/board", hook: (ctx) => useBoard(ctx, "udl") },
	{ name: "progress", to: "/p/orch/progress", hook: (ctx) => useProgress(ctx, "udl", "6w") },
	{ name: "inbox", to: "/p/orch/inbox", hook: (ctx) => useInbox(ctx, undefined, "udl") },
	{ name: "merge", to: "/p/orch/merge", hook: (ctx) => useInbox(ctx, undefined, "udl") },
	{ name: "actions", to: "/p/orch/actions", hook: (ctx) => useToDo(ctx, undefined, "udl") },
	{ name: "questions", to: "/p/orch/questions", hook: (ctx) => useQuestions(ctx, "udl") },
	{ name: "agents", to: "/p/orch/agents", hook: (ctx) => useAgents(ctx) },
];

describe("hovering a page opens the page's own store", () => {
	for (const one of cases) {
		it(`the hover's calls for ${one.name} equal the page's, and each happens once`, async () => {
			const plain = fakeCtx((name) => ANSWERS[name] as never);
			const page = renderHook(() => one.hook(plain.ctx));
			await waitFor(() => expect(plain.calls.length).toBeGreaterThan(0));
			await settle();
			const pageCalls = plain.calls.map((call) => ({ ...call }));
			page.unmount();
			clearKept();

			const warmed = fakeCtx((name) => ANSWERS[name] as never);
			warmPage(warmed.ctx, one.to, "udl");
			await settle();
			expect(warmed.calls).toEqual(pageCalls);
			expect(keptCount()).toBe(1);

			const after = renderHook(() => one.hook(warmed.ctx));
			await settle();
			expect(warmed.calls).toEqual(pageCalls);
			after.unmount();
		});
	}

	it("warms under the address's workspace before any page has opened", async () => {
		window.history.replaceState({}, "", "/ui/w/udl/");
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		warmPage(fake.ctx, "/p/orch/board", "udl");
		await settle();
		const warmed = fake.calls.length;
		const page = renderHook(() => useBoard(fake.ctx, "udl"));
		await waitFor(() => expect(fake.calls.length).toBeGreaterThan(0));
		await settle();
		expect(fake.calls.length).toBe(warmed);
		page.unmount();
	});

	it("with no project chosen only the agents page is warmed", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		warmPage(fake.ctx, "/p/orch/board", "");
		warmPage(fake.ctx, "/p/orch/progress", "");
		warmPage(fake.ctx, "/p/orch/inbox", "");
		await settle();
		expect(fake.calls).toEqual([]);
		warmPage(fake.ctx, "/p/orch/agents", "");
		await settle();
		expect(fake.calls.map((call) => call.name)).toContain("orch_list_agents");
	});
});
