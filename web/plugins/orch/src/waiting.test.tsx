import { act, cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Bell } from "./bell";
import { setQuestionCount } from "./navCount";
import { flushReadDelay } from "./stores/once";
import { chooseProjectIn } from "./stores/project";
import { fakeCtx } from "./testing/fake";
import {
	hideWaiting,
	openWorkspace,
	refreshWaitingNow,
	showWaiting,
	sortWaiting,
	useWaiting,
	type WaitingLine,
	waitingHref,
	waitingLinesOf,
} from "./waiting";

afterEach(() => {
	vi.useRealTimers();
	vi.unstubAllGlobals();
	window.history.replaceState(null, "", "/");
});

describe("waiting lines and links", () => {
	it("reads the open workspace from the address, decoding it, defaulting when none", () => {
		window.history.replaceState(null, "", "/ui/w/team-a/p/orch/board");
		expect(openWorkspace()).toBe("team-a");
		window.history.replaceState(null, "", "/ui/w/a%20b/");
		expect(openWorkspace()).toBe("a b");
		window.history.replaceState(null, "", "/ui/w/%zz/");
		expect(openWorkspace()).toBe("%zz");
		window.history.replaceState(null, "", "/ui/");
		expect(openWorkspace()).toBe("default");
	});

	it("keeps only lines with a kind and a key, and defaults what is missing", () => {
		const lines = waitingLinesOf("alpha", {
			lines: [
				{ kind: "question", key: "Q-1", title: "T", project: "p" },
				{ kind: "", key: "Q-2" },
				{ kind: "action" },
				{ kind: "merge", key: "1.1", task: "1.1", since: "2026-12-26T00:00:00Z", blocking: true },
				"nonsense",
			],
		});
		expect(lines).toHaveLength(2);
		expect(lines[0]).toMatchObject({
			workspace: "alpha",
			key: "Q-1",
			blocking: false,
			since: null,
			task: null,
		});
		expect(lines[1]).toMatchObject({ task: "1.1", blocking: true });
		expect(waitingLinesOf("alpha", {})).toEqual([]);
	});

	it("sorts blocking first, then newest, with no date last", () => {
		const make = (key: string, blocking: boolean, since: string | null): WaitingLine => ({
			workspace: "alpha",
			kind: "question",
			key,
			title: key,
			project: "p",
			blocking,
			since,
			task: null,
		});
		const sorted = sortWaiting([
			make("old", false, "2026-12-25T00:00:00Z"),
			make("none", false, null),
			make("bad", false, "not-a-date"),
			make("new", false, "2026-12-26T00:00:00Z"),
			make("blocked-old", true, "2026-12-24T00:00:00Z"),
			make("blocked-new", true, "2026-12-25T12:00:00Z"),
		]);
		expect(sorted.map((one) => one.key)).toEqual([
			"blocked-new",
			"blocked-old",
			"new",
			"old",
			"none",
			"bad",
		]);
	});

	it("names the line's project in every kind of page address", () => {
		const base: WaitingLine = {
			workspace: "beta",
			kind: "question",
			key: "Q-1",
			title: "T",
			project: "p",
			blocking: false,
			since: null,
			task: null,
		};
		const cases: readonly [WaitingLine, string][] = [
			[base, "/ui/w/beta/p/orch/questions/Q-1?project=p"],
			[{ ...base, kind: "merge", task: "1.1" }, "/ui/w/beta/p/orch/merge?project=p#merge-1.1"],
			[{ ...base, kind: "merge", task: null }, "/ui/w/beta/p/orch/merge?project=p"],
			[
				{ ...base, kind: "action", key: "A-1", task: "1.1" },
				"/ui/w/beta/p/orch/actions?project=p#A-1",
			],
			[
				{ ...base, kind: "action", key: "A-1", task: null },
				"/ui/w/beta/p/orch/actions?project=p#A-1",
			],
			[
				{ ...base, kind: "answer", key: "A-1", owner_kind: "action", task: null },
				"/ui/w/beta/p/orch/actions?project=p#A-1",
			],
			[
				{ ...base, kind: "answer", key: "T-1", owner_kind: "task", task: null },
				"/ui/w/beta/p/orch/tasks/T-1?project=p",
			],
			[
				{ ...base, kind: "answer", key: "F-1", owner_kind: "feature", task: null },
				"/ui/w/beta/p/orch/features/F-1?project=p",
			],
			[
				{ ...base, kind: "answer", key: "Q-2", owner_kind: "question", task: null },
				"/ui/w/beta/p/orch/questions/Q-2?project=p",
			],
			[
				{ ...base, kind: "answer", key: "X-1", owner_kind: "unknown", task: null },
				"/ui/w/beta/p/orch/inbox?project=p",
			],
			[{ ...base, kind: "task", task: "1.1" }, "/ui/w/beta/p/orch/tasks/1.1?project=p"],
			[{ ...base, kind: "other", task: null }, "/ui/w/beta/p/orch/actions?project=p"],
			[{ ...base, project: "" }, "/ui/w/beta/p/orch/questions/Q-1"],
		];
		for (const [line, href] of cases) {
			expect(waitingHref(line)).toBe(href);
		}
	});
});

describe("the waiting read", () => {
	it("falls back to the open workspace when the workspace list cannot be read", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response("no", { status: 503 })),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
		expect(fake.calls.find((one) => one.name === "orch_waiting")?.workspace).toBe("default");

		cleanup();
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => Promise.reject(new Error("offline"))),
		);
		const other = fakeCtx(async () => ({ lines: [] }));
		render(<Bell ctx={other.ctx} />);
		await waitFor(() => {
			expect(other.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
	});

	it("takes only string names from the workspace list, and falls back when it is empty or malformed", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () => new Response(JSON.stringify({ workspaces: ["alpha", 7] }), { status: 200 }),
			),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_waiting")).toHaveLength(1);
		});
		expect(fake.calls.find((one) => one.name === "orch_waiting")?.workspace).toBe("alpha");

		cleanup();
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: "nope" }), { status: 200 })),
		);
		const other = fakeCtx(async () => ({ lines: [] }));
		render(<Bell ctx={other.ctx} />);
		await waitFor(() => {
			expect(other.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
	});

	it("shows only the workspace when a line has no project, and drops the query from 'more' too", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () =>
					new Response(JSON.stringify({ workspaces: ["alpha", "beta"] }), { status: 200 }),
			),
		);
		const lines = Array.from({ length: 31 }, (_, index) => ({
			kind: "action",
			key: `A-${index + 1}`,
			title: `Action ${index + 1}`,
			project: "",
			since: `2026-12-26T00:${String(index).padStart(2, "0")}:00Z`,
		}));
		const fake = fakeCtx(async () => ({ lines }));
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
		fireEvent.click(screen.getByLabelText("62 things wait on you"));
		const first = screen.getAllByRole("link")[0];
		expect(first?.textContent).toContain("alpha");
		expect(first?.textContent).not.toContain("›");
		expect(screen.getByRole("link", { name: "and 32 more" }).getAttribute("href")).toBe(
			"/ui/w/alpha/p/orch/inbox",
		);
	});

	it("stops without an answer when the page goes while a read is in flight", async () => {
		let release = () => {};
		const waiting = new Promise<void>((resolve) => {
			release = resolve;
		});
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => {
				await waiting;
				return new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 });
			}),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		const view = render(<Bell ctx={fake.ctx} />);
		view.unmount();
		release();
		await act(async () => {
			await Promise.resolve();
		});
	});

	it("reads all when an event arrives before the workspace list is known", async () => {
		let release = () => {};
		const gate = new Promise<void>((resolve) => {
			release = resolve;
		});
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => {
				await gate;
				return new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 });
			}),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		render(<Bell ctx={fake.ctx} />);
		await act(async () => {
			fake.emitChange("orch_question", "project:p", "alpha");
			release();
		});
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
	});

	it("asks every workspace again every ten minutes while visible, and not while hidden", async () => {
		vi.useFakeTimers();
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 })),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		render(<Bell ctx={fake.ctx} />);
		await act(async () => {
			await vi.advanceTimersByTimeAsync(1);
		});
		const before = fake.calls.filter((one) => one.name === "orch_waiting").length;
		expect(before).toBeGreaterThan(0);
		await act(async () => {
			await vi.advanceTimersByTimeAsync(600_000);
		});
		const after = fake.calls.filter((one) => one.name === "orch_waiting").length;
		expect(after).toBeGreaterThan(before);
		Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
		await act(async () => {
			await vi.advanceTimersByTimeAsync(600_000);
		});
		expect(fake.calls.filter((one) => one.name === "orch_waiting").length).toBe(after);
		Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
	});
});

describe("45.17 review: the waiting read across workspaces", () => {
	function Lines({ ctx }: { readonly ctx: ReturnType<typeof fakeCtx>["ctx"] }) {
		const waiting = useWaiting(ctx);
		return (
			<div data-testid="lines">
				{waiting.lines.map((one) => `${one.workspace}:${one.key}`).join(",")}
			</div>
		);
	}

	it("drops the lines of a workspace taken out of the list, and keeps the last list when it cannot be read", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		const lists = [
			() => new Response(JSON.stringify({ workspaces: ["alpha", "beta"] }), { status: 200 }),
			() => new Response("no", { status: 503 }),
			() => new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 }),
		];
		let turn = 0;
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => (lists[Math.min(turn++, lists.length - 1)] as () => Response)()),
		);
		const fake = fakeCtx(async (name, request) => {
			void request;
			const workspace = fake.calls.at(-1)?.workspace;
			if (name !== "orch_waiting") {
				return {};
			}
			return {
				lines: [{ kind: "question", key: `Q-${workspace}`, title: "T", project: "p" }],
			};
		});
		render(<Lines ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("alpha:Q-alpha,beta:Q-beta");
		});
		Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
		document.dispatchEvent(new Event("visibilitychange"));
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_waiting").length).toBeGreaterThanOrEqual(
				4,
			);
		});
		expect(screen.getByTestId("lines").textContent).toBe("alpha:Q-alpha,beta:Q-beta");
		document.dispatchEvent(new Event("visibilitychange"));
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("alpha:Q-alpha");
		});
	});

	it("reads again on a changed action or question and when the live connection comes back", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 })),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		render(<Lines ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
		for (const kind of ["orch_action", "orch_action", "orch_question"]) {
			const before = fake.calls.filter((one) => one.name === "orch_waiting").length;
			fake.emitChange(kind, "project:udl", "alpha");
			await waitFor(() => {
				expect(fake.calls.filter((one) => one.name === "orch_waiting").length).toBeGreaterThan(
					before,
				);
			});
		}
		const before = fake.calls.filter((one) => one.name === "orch_waiting").length;
		fake.setConnection("connecting");
		fake.setConnection("live");
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_waiting").length).toBeGreaterThan(
				before,
			);
		});
	});

	it("reads once for ten events at once, and a slow old answer never replaces a newer one", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 })),
		);
		let releaseOld = () => {};
		const old = new Promise<{ lines: unknown[] }>((resolve) => {
			releaseOld = () =>
				resolve({ lines: [{ kind: "question", key: "OLD", title: "Old", project: "p" }] });
		});
		let waitingCalls = 0;
		const fake = fakeCtx(async (name) => {
			if (name !== "orch_waiting") {
				return {};
			}
			waitingCalls += 1;
			if (waitingCalls === 1) {
				return old;
			}
			return { lines: [{ kind: "question", key: "NEW", title: "New", project: "p" }] };
		});
		render(<Lines ctx={fake.ctx} />);
		await waitFor(() => {
			expect(waitingCalls).toBe(1);
		});
		await act(async () => {
			for (let index = 0; index < 10; index += 1) {
				fake.emitChange("orch_question", "project:p", "alpha");
			}
		});
		await waitFor(() => {
			expect(waitingCalls).toBe(2);
		});
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("alpha:NEW");
		});
		await act(async () => {
			releaseOld();
			await Promise.resolve();
		});
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("alpha:NEW");
		});
		expect(waitingCalls).toBe(2);
	});

	it("drops a workspace whose read is refused and keeps one whose read only failed", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () =>
					new Response(JSON.stringify({ workspaces: ["alpha", "beta"] }), { status: 200 }),
			),
		);
		let phase = "good";
		const fake = fakeCtx(async (name, _request) => {
			if (name !== "orch_waiting") {
				return {};
			}
			const workspace = fake.calls.at(-1)?.workspace;
			if (phase === "good") {
				return { lines: [{ kind: "question", key: `Q-${workspace}`, title: "T", project: "p" }] };
			}
			if (workspace === "alpha") {
				throw Object.assign(new Error("not allowed"), { status: 403 });
			}
			throw new Error("offline");
		});
		render(<Lines ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("alpha:Q-alpha,beta:Q-beta");
		});
		phase = "mixed";
		Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
		document.dispatchEvent(new Event("visibilitychange"));
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("beta:Q-beta");
		});
	});

	it("does not read the open workspace when the list no longer names it", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["beta"] }), { status: 200 })),
		);
		const fake = fakeCtx(async (name) => {
			if (name !== "orch_waiting") {
				return {};
			}
			return { lines: [{ kind: "question", key: "Q", title: "T", project: "p" }] };
		});
		render(<Lines ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
		const before = fake.calls.filter((one) => one.name === "orch_waiting").length;
		await act(async () => {
			fake.emitChange("orch_question", "project:p", "alpha");
		});
		expect(fake.calls.filter((one) => one.name === "orch_waiting").length).toBe(before);
	});

	it("counts every open question in the menu, whatever workspace and project is open (45.41)", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		localStorage.clear();
		localStorage.setItem("udl.orch.project:alpha", "two");
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () =>
					new Response(JSON.stringify({ workspaces: ["alpha", "beta"] }), { status: 200 }),
			),
		);
		const fake = fakeCtx(async () => ({}));
		fake.ctx.callIn = async (workspace) => ({
			lines:
				workspace === "alpha"
					? [
							{ kind: "question", key: "Q-1", title: "One", project: "one" },
							{ kind: "question", key: "Q-2", title: "Two", project: "two" },
							{ kind: "action", key: "A-1", title: "To do", project: "two" },
						]
					: [{ kind: "question", key: "Q-1", title: "Beta", project: "one" }],
		});
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.navCounts.at(-1)).toEqual({ route: "questions", count: 3 });
		});
		await act(async () => {
			chooseProjectIn("alpha", "one");
		});
		expect(fake.navCounts.at(-1)).toEqual({ route: "questions", count: 3 });
		// (A page that read its own project just now is newer than the bell.)
		act(() => {
			setQuestionCount(fake.ctx, "one", 0);
		});
		expect(fake.navCounts.at(-1)).toEqual({ route: "questions", count: 2 });
		localStorage.clear();
	});
});

describe("a page's own action in the waiting read", () => {
	it("hides a line at once and puts it back when the action was refused", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 })),
		);
		const fake = fakeCtx(async (name) => {
			if (name !== "orch_waiting") {
				return {};
			}
			return {
				lines: [{ kind: "action", key: "A-1", title: "Buy a domain", project: "p" }],
			};
		});
		function Lines({ ctx }: { readonly ctx: ReturnType<typeof fakeCtx>["ctx"] }) {
			const waiting = useWaiting(ctx);
			return (
				<div data-testid="lines">
					{waiting.lines.map((one) => `${one.workspace}:${one.key}`).join(",")}
				</div>
			);
		}
		render(<Lines ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("alpha:A-1");
		});
		await act(async () => {
			hideWaiting("action", "A-1", "p", "alpha");
		});
		expect(screen.getByTestId("lines").textContent).toBe("");
		await act(async () => {
			showWaiting("action", "A-1", "p", "alpha");
		});
		expect(screen.getByTestId("lines").textContent).toBe("alpha:A-1");
	});
});

describe("hidden waiting lines per project and after a read", () => {
	it("keeps A-2 of another project visible and forgets a line gone from the read", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["alpha"] }), { status: 200 })),
		);
		let lines = [
			{ kind: "action", key: "A-2", title: "One", project: "p1" },
			{ kind: "action", key: "A-2", title: "Two", project: "p2" },
		];
		const fake = fakeCtx(async (name) => {
			if (name !== "orch_waiting") {
				return {};
			}
			return { lines };
		});
		function Lines({ ctx }: { readonly ctx: ReturnType<typeof fakeCtx>["ctx"] }) {
			const waiting = useWaiting(ctx);
			return (
				<div data-testid="lines">
					{waiting.lines.map((one) => `${one.project}:${one.key}`).join(",")}
				</div>
			);
		}
		render(<Lines ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("p1:A-2,p2:A-2");
		});
		await act(async () => {
			hideWaiting("action", "A-2", "p1", "alpha");
		});
		expect(screen.getByTestId("lines").textContent).toBe("p2:A-2");
		// (A read that still has the hidden line keeps it hidden.)
		await act(async () => {
			refreshWaitingNow();
			flushReadDelay();
		});
		expect(screen.getByTestId("lines").textContent).toBe("p2:A-2");
		// (The line comes back in a read that no longer has it: hidden is forgotten.)
		lines = [];
		await act(async () => {
			refreshWaitingNow();
			flushReadDelay();
		});
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("");
		});
		lines = [{ kind: "action", key: "A-2", title: "One", project: "p1" }];
		await act(async () => {
			refreshWaitingNow();
			flushReadDelay();
		});
		await waitFor(() => {
			expect(screen.getByTestId("lines").textContent).toBe("p1:A-2");
		});
	});

	it("ignores a hide when no page is listening", () => {
		hideWaiting("action", "A-1", "p", "alpha");
		showWaiting("action", "A-1", "p", "alpha");
		expect(true).toBe(true);
	});
});
