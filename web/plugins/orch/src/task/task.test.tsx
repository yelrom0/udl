import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { fakeCtx, settle } from "../testing/fake";
import { TaskPage } from "./task";

/** What udl answers for 29.2: a ready task with a pull, a note, a question and a session. */
const ANSWERS: Record<string, unknown> = {
	orch_get_task: {
		feature: {
			key: "29",
			project: "udl",
			title: "Screens and the orch UI plugin",
			status: "active",
		},
		task: {
			key: "29.2",
			feature: "29",
			title: "The UI plugin's skeleton",
			state: "ready",
			spec: "## What it is\n\nA skeleton.",
			size: "L",
			needs: ["28.7"],
			assignee: "deepseek-a",
			repo: "yelrom0/udl",
			branch: "feat/29.2-ui-skeleton",
		},
		links: [
			{
				link_kind: "pull",
				url: "https://github.com/yelrom0/udl/pull/80",
				title: "The skeleton",
				state: { checks: "pass", review: "approved" },
			},
		],
		notes: [{ at: "2026-11-24T01:00:00Z", author: "claude", note_kind: "review", text: "Clean." }],
		questions: [{ key: "Q-8", title: "Screens", state: "answered", task: "29.2" }],
	},
	orch_estimate: { size: "L", estimate: "PT4H", worked: "PT1H20M" },
	orch_readiness: {
		ready: false,
		held: false,
		blockers: ["CI is red"],
		pending: ["ci"],
		open_items: [{ number: "1", status: "open", text: "a nit in docs" }],
		waited: 42,
	},
	orch_list_tasks: {
		project: "udl",
		tasks: [
			{ key: "29.2", feature: "29", state: "ready", needs: [] },
			{ key: "29.5", feature: "29", state: "open", needs: ["29.2"] },
		],
	},
	orch_list_agents: {
		items: [
			{
				agent: { name: "deepseek-a" },
				status: "working",
				session: { id: "s-1", agent: "deepseek-a", task: "29.2", state: "running" },
			},
		],
	},
};

/** The page, drawn, once its read has answered. */
async function read() {
	await settle();
	await screen.findByRole("heading", { level: 1, name: "Task 29.2" });
}

describe("a task link in another project (45.39)", () => {
	const THREE = {
		projects: [
			{ name: "analytics", title: "Analytics" },
			{ name: "platform", title: "Platform" },
			{ name: "udl", title: "UDL" },
		],
	};
	it("locates a key whose read says does_not_exist, whatever the words", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") return THREE;
			if (name === "orch_locate") return { found: [{ project: "platform", key: "29.2" }] };
			if (name === "orch_get_task") {
				if (request.project === "analytics") {
					throw Object.assign(new Error("There is nothing called that here"), {
						code: "does_not_exist",
						status: 404,
					});
				}
				return ANSWERS.orch_get_task as never;
			}
			return ANSWERS[name] as never;
		});
		render(
			<TaskPage
				ctx={fake.ctx}
				params={{ key: "29.2" }}
				path="tasks/$key"
				search={{ project: "analytics" }}
			/>,
		);
		await screen.findByText("The UI plugin's skeleton");
		expect(fake.calls.some((one) => one.name === "orch_locate")).toBe(true);
	});
	it("shows a network error without asking locate", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") return THREE;
			if (name === "orch_get_task") throw new Error("network down");
			return ANSWERS[name] as never;
		});
		render(
			<TaskPage
				ctx={fake.ctx}
				params={{ key: "29.2" }}
				path="tasks/$key"
				search={{ project: "analytics" }}
			/>,
		);
		expect(await screen.findByText("network down")).toBeTruthy();
		expect(fake.calls.some((one) => one.name === "orch_locate")).toBe(false);
	});
	it("reads the next key at once in its address's project", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") return THREE;
			if (name === "orch_get_task") {
				const base = ANSWERS.orch_get_task as {
					task: Record<string, unknown>;
				};
				return {
					...(ANSWERS.orch_get_task as object),
					task: { ...base.task, key: String(request.key), title: `Task ${String(request.key)}` },
				};
			}
			return ANSWERS[name] as never;
		});
		const view = (key: string) => (
			<TaskPage
				ctx={fake.ctx}
				params={{ key }}
				path="tasks/$key"
				search={{ project: "platform" }}
			/>
		);
		const { rerender } = render(view("29.2"));
		await waitFor(() => {
			expect(
				fake.calls.some((one) => one.name === "orch_get_task" && one.request.key === "29.2"),
			).toBe(true);
		});
		rerender(view("29.5"));
		await waitFor(() => {
			expect(
				fake.calls.some((one) => one.name === "orch_get_task" && one.request.key === "29.5"),
			).toBe(true);
		});
		expect(fake.calls.some((one) => one.name === "orch_locate")).toBe(false);
		const last = fake.calls.filter((one) => one.name === "orch_get_task").at(-1);
		expect(last?.request).toMatchObject({ key: "29.5", project: "platform" });
	});
});

describe("a task's page (29.5)", () => {
	it("draws the task: its title, its state, its spec, its size and its estimate", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		expect(screen.getByText("The UI plugin's skeleton")).toBeTruthy();
		expect(screen.getByText("ready")).toBeTruthy();
		expect(screen.getByRole("heading", { name: "What it is" })).toBeTruthy();
		// (Its size, what that is expected to take, and what it has taken.)
		expect(screen.getByText("4h expected")).toBeTruthy();
		expect(screen.getByText("1h 20m worked")).toBeTruthy();
	});

	it("reaches its feature, and back", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		const back = screen.getByRole("link", { name: /Feature 29/ });
		expect(back.getAttribute("href")).toBe("/ui/p/orch/features/29");
		expect(back.textContent).toContain("Screens and the orch UI plugin");
	});

	it("links its assignee, its needs, what it unblocks, its questions and its session", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		expect(screen.getByRole("link", { name: "deepseek-a" }).getAttribute("href")).toBe(
			"/ui/p/orch/agents/deepseek-a",
		);
		const needs = screen.getByRole("list", { name: "Needs" });
		expect(within(needs).getByRole("link", { name: "28.7" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/28.7",
		);
		const unblocks = screen.getByRole("list", { name: "Unblocks" });
		expect(within(unblocks).getByRole("link", { name: "29.5" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/29.5",
		);
		expect(screen.getByRole("link", { name: "Q-8" }).getAttribute("href")).toBe(
			"/ui/p/orch/questions/Q-8",
		);
		// (The agent's page, at that session.)
		// (The contents list links "Session" too, so the session's own link is named by its agent.)
		expect(screen.getByRole("link", { name: /deepseek-a's session/i }).getAttribute("href")).toBe(
			"/ui/p/orch/agents/deepseek-a?session=s-1",
		);
	});

	it("draws the pull's readiness, with its blockers and the bot's items", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		const pull = screen.getByRole("region", { name: "Pull" });
		// (29.13 gives each section a stable id, for 29.14's contents list.)
		expect(pull.id).toBe("pull");
		expect(within(pull).getByRole("link", { name: /#80/ })).toBeTruthy();
		expect(within(pull).getByText("CI is red")).toBeTruthy();
		expect(within(pull).getByText("a nit in docs")).toBeTruthy();
		expect(within(pull).getByText("Not ready")).toBeTruthy();
	});

	it("moves the task to another state, and reads it again", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();
		const before = fake.calls.filter((one) => one.name === "orch_get_task").length;

		const move = screen.getByRole("combobox", { name: "Move to" });
		// (Every state but the one it is in: a person may move a task anywhere.)
		expect(within(move).queryByRole("option", { name: "ready" })).toBeNull();
		fireEvent.change(move, { target: { value: "in_progress" } });
		fireEvent.click(screen.getByRole("button", { name: "Move" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_move_task")?.request).toEqual({
			key: "29.2",
			project: "udl",
			to: "in_progress",
		});
		expect(fake.calls.filter((one) => one.name === "orch_get_task").length).toBe(before + 1);
	});

	it("leaves a person's name as a name: only an agent has a page", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_get_task") {
				return {
					...(ANSWERS.orch_get_task as object),
					task: {
						key: "29.2",
						feature: "29",
						title: "Held",
						state: "blocked",
						assignee: "user:owner",
					},
				};
			}
			return ANSWERS[name] as never;
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		expect(screen.getByText("user:owner")).toBeTruthy();
		expect(screen.queryByRole("link", { name: "user:owner" })).toBeNull();
	});

	it("links the question it waits on", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_get_task") {
				return {
					...(ANSWERS.orch_get_task as object),
					task: {
						key: "29.2",
						feature: "29",
						title: "Blocked",
						state: "blocked",
						blocked_on: "Q-8",
					},
				};
			}
			return ANSWERS[name] as never;
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		// (Its questions are linked too; the one it waits on is the one in "Waiting on".)
		const waiting = screen.getByLabelText("Waiting on");
		expect(within(waiting).getByRole("link", { name: "Q-8" }).getAttribute("href")).toBe(
			"/ui/p/orch/questions/Q-8",
		);
	});

	it("leaves a line of text it waits on as text", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_get_task") {
				return {
					...(ANSWERS.orch_get_task as object),
					task: {
						key: "29.2",
						feature: "29",
						title: "Blocked",
						state: "blocked",
						blocked_on: "CI",
					},
				};
			}
			return ANSWERS[name] as never;
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		const waiting = screen.getByLabelText("Waiting on");
		expect(waiting.textContent).toBe("Waiting on CI");
		expect(within(waiting).queryByRole("link")).toBeNull();
	});

	it("says why it is held", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_get_task") {
				return {
					...(ANSWERS.orch_get_task as object),
					task: {
						key: "29.2",
						feature: "29",
						title: "Held",
						state: "ready",
						hold: "built now, merged later",
					},
				};
			}
			return ANSWERS[name] as never;
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		expect(screen.getByText("Held: built now, merged later")).toBeTruthy();
	});

	it("offers the states it may move to now, after a move", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		const { rerender } = render(
			<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />,
		);
		await read();

		fireEvent.change(screen.getByRole("combobox", { name: "Move to" }), {
			target: { value: "blocked" },
		});
		expect((screen.getByRole("combobox", { name: "Move to" }) as HTMLSelectElement).value).toBe(
			"blocked",
		);

		// (The task moves on, and "blocked" is the state it is in now — not a move it may make.)
		const moved = fakeCtx((name) => {
			if (name === "orch_get_task") {
				return {
					...(ANSWERS.orch_get_task as object),
					task: { key: "29.2", feature: "29", title: "Moved", state: "blocked" },
				};
			}
			return ANSWERS[name] as never;
		});
		rerender(<TaskPage ctx={moved.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await settle();

		const box = screen.getByRole("combobox", { name: "Move to" }) as HTMLSelectElement;
		expect([...box.options].map((one) => one.value)).not.toContain("blocked");
		expect(box.value).toBe("open");
	});

	it("adds a note to the task's timeline", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "The bot is happy." },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_add_note")?.request).toEqual({
			owner_kind: "task",
			owner: "29.2",
			project: "udl",
			note_kind: "progress",
			text: "The bot is happy.",
		});
	});

	it("says what udl answered when the task cannot be read", async () => {
		const fake = fakeCtx(() => {
			throw new Error("no such task: '99.9'");
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "99.9" }} path="tasks/$key" search={{}} />);

		expect(await screen.findByText(/no such task/)).toBeTruthy();
	});
});

describe("a task's page's quiet edges (29.5)", () => {
	it("says so when it has no feature, nobody holds it, no pull and no session", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_get_task") {
				return {
					feature: null,
					task: { key: "29.9", title: "Alone", state: "open" },
					links: [],
					notes: [],
					questions: [],
				};
			}
			if (name === "orch_readiness") {
				return { ready: false, blockers: [], open_items: [], pending: [] };
			}
			if (name === "orch_list_agents") {
				return { items: [] };
			}
			return { size: null, estimate: null, worked: "" };
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.9" }} path="tasks/$key" search={{}} />);
		await screen.findByRole("heading", { level: 1, name: "Task 29.9" });
		await settle();

		expect(
			within(screen.getByRole("navigation", { name: "Breadcrumb" })).getByText("Task 29.9 Alone"),
		).toBeTruthy();
		expect(screen.getByText("Nobody.")).toBeTruthy();
		expect(screen.getByText("No pull yet.")).toBeTruthy();
		expect(screen.getByText("No session right now.")).toBeTruthy();
		expect(screen.getByText("Nothing: it waits on no other task.")).toBeTruthy();
		expect(screen.getByText("No questions about it.")).toBeTruthy();
		expect(screen.getByText("No spec yet.")).toBeTruthy();
		expect(screen.getByText("No notes yet.")).toBeTruthy();
	});

	it("says a pull is ready, or held, when udl does", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_readiness") {
				return { ready: true, held: true, blockers: [], open_items: [] };
			}
			return ANSWERS[name] as never;
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		const pull = screen.getByRole("region", { name: "Pull" });
		expect(within(pull).getByText("Ready to merge")).toBeTruthy();
		expect(within(pull).getByText("Held: built now, merged later.")).toBeTruthy();
	});

	it("says what udl answered when it refuses a move", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_move_task") {
				throw new Error("29.2 cannot move from 'ready' to 'done' by you");
			}
			return ANSWERS[name] as never;
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		fireEvent.change(screen.getByRole("combobox", { name: "Move to" }), {
			target: { value: "done" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Move" }));
		await settle();

		// (A refusal is said in a toast, and the page reads the task again.)
		expect(fake.toasts[0]?.message).toContain("cannot move");
		expect(fake.toasts[0]?.kind).toBe("error");
	});

	it("adds a link to the task", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		fireEvent.change(screen.getByRole("textbox", { name: "URL" }), {
			target: { value: "https://github.com/yelrom0/udl/commit/abc1234" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add link" }));
		await settle();

		expect(fake.calls.find((one) => one.name === "orch_add_link")?.request).toEqual({
			owner_kind: "task",
			owner: "29.2",
			project: "udl",
			link_kind: "pull",
			url: "https://github.com/yelrom0/udl/commit/abc1234",
		});
	});
});

describe("a task's page when its pull's readiness is unknown (29.5)", () => {
	it("says so beside the pull rather than dropping the page", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_readiness") {
				throw new Error("No github account is connected");
			}
			return ANSWERS[name] as never;
		});
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		const pull = screen.getByRole("region", { name: "Pull" });
		expect(within(pull).getByText("Whether it may be merged is not known right now.")).toBeTruthy();
		expect(within(pull).getByRole("link", { name: /#80/ })).toBeTruthy();
	});
});

describe("a task's contents (29.14)", () => {
	it("lists its sections, each an anchor on the page", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();

		const nav = screen.getByRole("navigation", { name: "Contents" });
		const links = Array.from(nav.querySelectorAll("a")).map((one) => one.getAttribute("href"));
		expect(links).toEqual([
			"#spec",
			"#notes",
			"#state",
			"#assignee",
			"#needs",
			"#unblocks",
			"#pull",
			"#guards",
			"#tests",
			"#links",
			"#questions",
			"#session",
		]);
		for (const href of links) {
			expect(document.getElementById((href ?? "").slice(1))).not.toBeNull();
		}
	});
});

describe("the guards of a task's last push", () => {
	it("draws each state in words, the failed one open, used again and no push yet", async () => {
		const answer = {
			...(ANSWERS.orch_get_task as Record<string, unknown>),
			last_push: {
				job: "j-1",
				state: "failed",
				guard_files: ["Makefile"],
				guards: [
					{
						name: "lint",
						title: "Lint",
						state: "failed",
						required: true,
						exit_code: 1,
						seconds: 2,
						why: "lint failed",
						used_again: false,
						output: "the last words of lint",
					},
					{
						name: "unit",
						title: "Unit",
						state: "passed",
						required: true,
						exit_code: 0,
						seconds: 3,
						why: null,
						used_again: true,
						output: "",
					},
					{
						name: "e2e",
						title: "E2E",
						state: "not_run",
						required: true,
						exit_code: null,
						seconds: null,
						why: "`lint` failed",
						used_again: false,
						output: "",
					},
				],
			},
		};
		const fake = fakeCtx((name) => (name === "orch_get_task" ? answer : ANSWERS[name]) as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();
		expect(screen.getByText("Changes its own checks: Makefile")).toBeTruthy();
		expect(screen.getByText("failed")).toBeTruthy();
		expect(screen.getByText("passed")).toBeTruthy();
		expect(screen.getByText("not run")).toBeTruthy();
		expect(screen.getByText("used again")).toBeTruthy();
		expect(screen.getByText("2s")).toBeTruthy();
		expect(screen.getByText("the last words of lint")).toBeTruthy();
		const open = screen.getByText("Output").closest("details");
		expect(open?.hasAttribute("open")).toBe(true);
	});

	it("says nothing was pushed yet when there is no last push", async () => {
		const fake = fakeCtx((name) => ANSWERS[name] as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();
		expect(screen.getByText("Nothing pushed yet.")).toBeTruthy();
	});

	it("draws a running guard without output, and hides output for one that passed", async () => {
		const answer = {
			...(ANSWERS.orch_get_task as Record<string, unknown>),
			last_push: {
				job: "j-2",
				state: "running",
				guard_files: [],
				guards: [
					{
						name: "lint",
						title: "",
						state: "running",
						required: false,
						exit_code: null,
						seconds: null,
						why: "",
						used_again: false,
						output: "still running",
					},
					{
						name: "unit",
						title: "Unit",
						state: "passed",
						required: true,
						exit_code: 0,
						seconds: 1,
						why: null,
						used_again: false,
						output: "passing output",
					},
				],
			},
		};
		const fake = fakeCtx((name) => (name === "orch_get_task" ? answer : ANSWERS[name]) as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();
		expect(screen.getByText("lint")).toBeTruthy();
		expect(screen.getByText("running")).toBeTruthy();
		expect(screen.getByText("not required")).toBeTruthy();
		expect(screen.queryByText("still running")).toBeNull();
		expect(screen.queryByText("passing output")).toBeNull();
	});

	it("says no guards ran when the last push had none", async () => {
		const answer = {
			...(ANSWERS.orch_get_task as Record<string, unknown>),
			last_push: { job: "j-3", state: "passed", guard_files: [], guards: [] },
		};
		const fake = fakeCtx((name) => (name === "orch_get_task" ? answer : ANSWERS[name]) as never);
		render(<TaskPage ctx={fake.ctx} params={{ key: "29.2" }} path="tasks/$key" search={{}} />);
		await read();
		expect(screen.getByText("No guards ran on the last push.")).toBeTruthy();
	});
});
