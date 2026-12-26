import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { JsonObject } from "@udl/ui-sdk";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { createStore } from "zustand/vanilla";
import { asError } from "../../../packages/shell/src/api";
import { BoardPage } from "./board/board";
import { InboxPage } from "./inbox/inbox";
import { ActionsPageView, MergePageView } from "./merge/page";
import { QaPage } from "./qa/qa";
import { SearchPage } from "./searchPage";
import { chooseProject } from "./stores/project";
import { fakeCtx } from "./testing/fake";

const PROJECTS = {
	projects: [
		{ name: "one", title: "One" },
		{ name: "two", title: "Two" },
	],
};

function emptyInbox(project: string, over: JsonObject = {}): JsonObject {
	return {
		project,
		who: "me",
		auto_merge: false,
		merger: "",
		merge: {
			project,
			auto_merge: false,
			merger: "",
			ready: [],
			coming: [],
			held: [],
			done: [],
		},
		questions: [],
		actions: [],
		agents: [],
		updated_at: "2026-11-23T13:30:00Z",
		...over,
	};
}

beforeEach(() => {
	localStorage.clear();
	window.history.replaceState(null, "", "/ui/");
});

describe("the pages that work in a project (45.12)", () => {
	it("inbox reads and answers the project chosen in the menu", async () => {
		chooseProject("two");
		const question = {
			key: "Q-8",
			title: "Keep it?",
			text: "",
			asked_by: "a",
			to: "humans",
			state: "open",
			task: null,
			options: ["Keep it"],
			blocking: true,
			answer: null,
			answered_by: null,
			outcome: null,
			escalated: false,
		};
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project), { questions: [question] });
			}
			return {};
		});
		render(<InboxPage ctx={fake.ctx} path="inbox" params={{}} search={{}} />);
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "Keep it" })).toBeTruthy();
		});

		expect(
			fake.calls.filter((one) => one.name === "orch_inbox").map((one) => one.request.project),
		).toEqual(["two"]);

		fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_answer")).toBe(true);
		});
		expect(fake.calls.find((one) => one.name === "orch_answer")?.request).toMatchObject({
			project: "two",
			key: "Q-8",
			answer: "Keep it",
		});
	});

	it("board, Q&A, search, merge and actions all name the chosen project", async () => {
		chooseProject("two");
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project));
			}
			if (name === "orch_list_features") {
				return { project: String(request.project), features: [] };
			}
			if (name === "orch_list_questions") {
				return { project: String(request.project), questions: [] };
			}
			if (name === "orch_search") {
				return { project: String(request.project), query: "bug", tasks: [] };
			}
			return {};
		});
		render(
			<>
				<BoardPage ctx={fake.ctx} path="board" params={{}} search={{}} />
				<QaPage ctx={fake.ctx} path="questions" params={{}} search={{}} />
				<SearchPage ctx={fake.ctx} path="search" params={{}} search={{ q: "bug" }} />
				<MergePageView ctx={fake.ctx} path="merge" params={{}} search={{}} />
				<ActionsPageView ctx={fake.ctx} path="actions" params={{}} search={{}} />
			</>,
		);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_list_features")).toHaveLength(1);
			expect(fake.calls.filter((one) => one.name === "orch_list_questions")).toHaveLength(1);
			expect(fake.calls.filter((one) => one.name === "orch_search")).toHaveLength(1);
			expect(fake.calls.filter((one) => one.name === "orch_inbox")).toHaveLength(2);
		});

		for (const name of ["orch_list_features", "orch_list_questions", "orch_search", "orch_inbox"]) {
			const made = fake.calls.filter((one) => one.name === name);
			expect(made.length).toBeGreaterThan(0);
			for (const call of made) {
				expect([name, call.request.project]).toEqual([name, "two"]);
			}
		}
	});

	it("a project that is gone is one sentence, with no read for it", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			throw new Error("should not be asked");
		});
		render(<SearchPage ctx={fake.ctx} path="search" params={{}} search={{ project: "gone" }} />);
		await waitFor(() => {
			expect(
				screen.getByText("That project isn't available. Choose another project."),
			).toBeTruthy();
		});
		expect(fake.calls.some((one) => one.name === "orch_search")).toBe(false);
	});

	it("the address names the project, and a new address reads the new project", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_list_questions") {
				return { project: String(request.project), questions: [] };
			}
			return {};
		});
		const view = (search: Record<string, string>) => (
			<QaPage ctx={fake.ctx} path="questions" params={{}} search={search} />
		);
		const { rerender } = render(view({ project: "one" }));
		await waitFor(() => {
			expect(
				fake.calls.some(
					(one) => one.name === "orch_list_questions" && one.request.project === "one",
				),
			).toBe(true);
		});
		rerender(view({ project: "two" }));
		await waitFor(() => {
			expect(
				fake.calls.some(
					(one) => one.name === "orch_list_questions" && one.request.project === "two",
				),
			).toBe(true);
		});
	});
});

describe("the bell, the question page and their links (45.12)", () => {
	it("bell asks every workspace for what waits and lists the chosen project's line", async () => {
		chooseProject("two");
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_waiting") {
				return {
					lines: [
						{ kind: "question", key: "Q-1", title: "In two", project: "two", blocking: true },
					],
				};
			}
			return {};
		});
		const { Bell } = await import("./bell");
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_waiting")).toBe(true);
		});
		expect(fake.calls.find((one) => one.name === "orch_waiting")?.workspace).toBe("default");
		fireEvent.click(screen.getByLabelText("1 thing waits on you"));
		expect(screen.getByRole("link", { name: /Q-1.*In two/ })).toBeTruthy();
	});

	it("a question page whose project changed opens the Q&A list for the new project", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_get_question") {
				const said = `There is no question called 'Q-1' in '${String(request.project)}'`;
				throw asError(
					{ code: "does_not_exist", message: said },
					new Response(null, { status: 404 }),
				);
			}
			return {};
		});
		const { QuestionPageView } = await import("./qa/page");
		const view = (project: string) => (
			<QuestionPageView ctx={fake.ctx} questionKey="Q-1" search={{ project }} />
		);
		const { rerender } = render(view("one"));
		await waitFor(() => {
			expect(screen.getByRole("alert").textContent).toContain("no question called");
		});
		expect(fake.navigations).toEqual([]);
		rerender(view("two"));
		await waitFor(() => {
			expect(fake.navigations).toContain("/p/orch/questions?project=two");
		});
	});

	it("reads the project list again when a new reader comes after a failure", async () => {
		let lists = 0;
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				lists += 1;
				if (lists === 1) {
					throw new Error("the database is closed");
				}
				return PROJECTS;
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project));
			}
			return {};
		});
		const { ProjectMenu } = await import("./ProjectMenu");
		const view = render(
			<>
				<ProjectMenu ctx={fake.ctx} />
				<BoardPage ctx={fake.ctx} path="board" params={{}} search={{}} />
			</>,
		);
		expect(await screen.findByText("the database is closed")).toBeTruthy();
		view.rerender(
			<>
				<ProjectMenu ctx={fake.ctx} />
				<InboxPage ctx={fake.ctx} path="inbox" params={{}} search={{}} />
			</>,
		);
		expect(
			await screen.findByText(
				"What needs you: questions, PRs ready to merge, and things only a person can do.",
			),
		).toBeTruthy();
		expect(lists).toBe(2);
	});

	it("shows a timeout or a refusal on a question page, and a missing key opened from a link", async () => {
		for (const [said, code, status, changed] of [
			["udl did not answer in time", "timeout", 504, false],
			["not allowed to read it", "not_allowed", 403, false],
			["There is no question called 'Q-1' in 'two'", "does_not_exist", 404, false],
			["udl did not answer in time", "timeout", 504, true],
		] as const) {
			const fake = fakeCtx((name) => {
				if (name === "orch_list_projects") {
					return PROJECTS;
				}
				if (name === "orch_get_question") {
					throw asError({ code, message: said }, new Response(null, { status }));
				}
				return {};
			});
			const { QuestionPageView } = await import("./qa/page");
			const view = (project: string) => (
				<QuestionPageView ctx={fake.ctx} questionKey="Q-1" search={{ project }} />
			);
			const { rerender, unmount } = render(view("two"));
			if (changed) {
				// (The page was opened with `two` and changed to `one`: a timeout still shows.)
				rerender(view("one"));
			}
			await waitFor(() => {
				expect(screen.getByRole("alert").textContent).toContain(said);
			});
			expect(fake.navigations).toEqual([]);
			unmount();
		}
	});

	it("knows a missing question by udl's code and status, not its words", async () => {
		for (const [said, code, status, goes] of [
			["No such question here", "does_not_exist", 404, true],
			["There is no question called 'Q-1' in 'two'", "not_allowed", 403, false],
			["There is no question called 'Q-1' in 'two'", "does_not_exist", 400, false],
		] as const) {
			const fake = fakeCtx((name) => {
				if (name === "orch_list_projects") {
					return PROJECTS;
				}
				if (name === "orch_get_question") {
					throw asError({ code, message: said }, new Response(null, { status }));
				}
				return {};
			});
			const { QuestionPageView } = await import("./qa/page");
			const view = (project: string) => (
				<QuestionPageView ctx={fake.ctx} questionKey="Q-1" search={{ project }} />
			);
			const { rerender, unmount } = render(view("one"));
			await waitFor(() => {
				expect(screen.getByRole("alert").textContent).toContain(said);
			});
			rerender(view("two"));
			if (goes) {
				await waitFor(() => {
					expect(fake.navigations).toContain("/p/orch/questions?project=two");
				});
			} else {
				await waitFor(() => {
					expect(screen.getByRole("alert").textContent).toContain(said);
				});
				expect(fake.navigations).toEqual([]);
			}
			unmount();
		}
	});

	it("a page with no project draws its empty state, with no error and no alert", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [] };
			}
			throw new Error(`should not be asked: ${name}`);
		});
		const { unmount } = render(
			<>
				<InboxPage ctx={fake.ctx} path="inbox" params={{}} search={{}} />
				<QaPage ctx={fake.ctx} path="questions" params={{}} search={{}} />
				<SearchPage ctx={fake.ctx} path="search" params={{}} search={{ q: "bug" }} />
				<MergePageView ctx={fake.ctx} path="merge" params={{}} search={{}} />
				<ActionsPageView ctx={fake.ctx} path="actions" params={{}} search={{}} />
			</>,
		);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_list_projects")).toBe(true);
		});
		expect(screen.queryAllByRole("alert")).toHaveLength(0);
		expect(screen.queryByText("There is no project to work in yet.")).toBeNull();
		expect(
			screen.getAllByText(
				"What needs you: questions, PRs ready to merge, and things only a person can do.",
			).length,
		).toBeGreaterThan(0);
		expect(
			screen.getByText("What agents are asking, and what was decided: the blocking ones first."),
		).toBeTruthy();
		unmount();
	});

	it("the bell and the widget say nothing waits when there is no project", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [] };
			}
			throw new Error(`should not be asked: ${name}`);
		});
		const { Bell } = await import("./bell");
		const { Widget } = await import("./widget");
		render(
			<>
				<Bell ctx={fake.ctx} />
				<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />
			</>,
		);
		await waitFor(() => {
			expect(screen.getByLabelText("Nothing waits on you")).toBeTruthy();
		});
		expect(screen.getByText("Nothing waits on a person.")).toBeTruthy();
		expect(screen.queryByText("Reading what waits on a person…")).toBeNull();
	});

	it("draws the shared list to a new reader and reads again behind it", async () => {
		let lists = 0;
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				lists += 1;
				return lists === 1
					? {
							projects: [
								{ name: "one", title: "One" },
								{ name: "two", title: "Two" },
							],
						}
					: {
							projects: [
								{ name: "three", title: "Three" },
								{ name: "four", title: "Four" },
							],
						};
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project ?? ""));
			}
			return {};
		});
		const { ProjectMenu } = await import("./ProjectMenu");
		const first = render(<ProjectMenu ctx={fake.ctx} />);
		await waitFor(() => expect(screen.getByRole("button", { name: "one" })).toBeTruthy());
		first.unmount();
		const second = render(<ProjectMenu ctx={fake.ctx} />);
		// (The old list is drawn at once; the new read comes behind it.)
		expect(screen.getByRole("button", { name: "one" })).toBeTruthy();
		await waitFor(() => expect(screen.queryByRole("button", { name: "one" })).toBeNull());
		expect(screen.getByRole("button")).toBeTruthy();
		expect(lists).toBe(2);
		second.unmount();
	});

	it("drops the project list when the person changes", async () => {
		let lists = 0;
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				lists += 1;
				return lists === 1
					? {
							projects: [
								{ name: "one", title: "One" },
								{ name: "two", title: "Two" },
							],
						}
					: {
							projects: [
								{ name: "three", title: "Three" },
								{ name: "four", title: "Four" },
							],
						};
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project ?? ""));
			}
			return {};
		});
		const person = createStore(() => ({ id: "alice" as string | null }));
		Object.assign(fake.ctx.stores, {
			person: {
				getState: () => person.getState(),
				subscribe: (listener: (state: { id: string | null }) => void) => person.subscribe(listener),
			},
		});
		const { ProjectMenu } = await import("./ProjectMenu");
		const view = render(<ProjectMenu ctx={fake.ctx} />);
		await waitFor(() => expect(screen.getByRole("button", { name: "one" })).toBeTruthy());
		person.setState({ id: "bob" });
		await waitFor(() => expect(screen.queryByRole("button", { name: "one" })).toBeNull());
		expect(screen.getByRole("button")).toBeTruthy();
		expect(lists).toBe(2);
		view.unmount();
	});

	it("drops the project list when the workspace changes", async () => {
		let lists = 0;
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				lists += 1;
				return lists === 1
					? {
							projects: [
								{ name: "one", title: "One" },
								{ name: "two", title: "Two" },
							],
						}
					: {
							projects: [
								{ name: "three", title: "Three" },
								{ name: "four", title: "Four" },
							],
						};
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project ?? ""));
			}
			return {};
		});
		window.history.replaceState({}, "", "/ui/w/a/board");
		const { ProjectMenu } = await import("./ProjectMenu");
		const view = render(<ProjectMenu ctx={fake.ctx} />);
		await waitFor(() => expect(screen.getByRole("button", { name: "one" })).toBeTruthy());
		window.history.replaceState({}, "", "/ui/w/b/board");
		view.rerender(<ProjectMenu ctx={fake.ctx} />);
		await waitFor(() => expect(screen.queryByRole("button", { name: "one" })).toBeNull());
		expect(screen.getByRole("button")).toBeTruthy();
		expect(lists).toBe(2);
		view.unmount();
		window.history.replaceState({}, "", "/");
	});

	it("draws no old list and warns nothing when the workspace changes with two readers", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return {
					projects: [
						{ name: "one", title: "One" },
						{ name: "two", title: "Two" },
					],
				};
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project ?? ""));
			}
			return {};
		});
		const error = vi.spyOn(console, "error").mockImplementation(() => {});
		window.history.replaceState({}, "", "/ui/w/a/board");
		const { ProjectMenu } = await import("./ProjectMenu");
		const view = render(
			<>
				<ProjectMenu ctx={fake.ctx} />
				<ProjectMenu ctx={fake.ctx} />
			</>,
		);
		await waitFor(() => expect(screen.getAllByRole("button", { name: "one" }).length).toBe(2));
		window.history.replaceState({}, "", "/ui/w/b/board");
		view.rerender(
			<>
				<ProjectMenu ctx={fake.ctx} />
				<ProjectMenu ctx={fake.ctx} />
			</>,
		);
		await waitFor(() => expect(screen.queryAllByRole("button", { name: "one" })).toHaveLength(0));
		expect(error).not.toHaveBeenCalled();
		error.mockRestore();
		view.unmount();
		window.history.replaceState({}, "", "/");
	});

	it("shares one project list across the page, the menu, the bell, the chat and the widget", async () => {
		const { ProjectMenu } = await import("./ProjectMenu");
		const { Bell } = await import("./bell");
		const { Widget } = await import("./widget");
		const { useKeys } = await import("./hooks");
		const ChatKeys = ({ ctx }: { readonly ctx: typeof fake.ctx }) => {
			useKeys(ctx);
			return null;
		};
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project));
			}
			if (name === "orch_list_features") {
				return { project: String(request.project), features: [] };
			}
			if (name === "orch_list_tasks") {
				return { project: String(request.project), tasks: [] };
			}
			if (name === "orch_list_questions") {
				return { project: String(request.project), questions: [] };
			}
			return {};
		});
		render(
			<>
				<BoardPage ctx={fake.ctx} path="board" params={{}} search={{}} />
				<ProjectMenu ctx={fake.ctx} />
				<Bell ctx={fake.ctx} />
				<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />
				<ChatKeys ctx={fake.ctx} />
			</>,
		);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_list_projects").length).toBe(1);
		});
		await new Promise((done) => setTimeout(done, 0));
		expect(fake.calls.filter((one) => one.name === "orch_list_projects")).toHaveLength(1);
	});

	it("the Q&A list's links carry the project", async () => {
		chooseProject("two");
		const question = {
			key: "Q-1",
			project: "two",
			title: "Keep it?",
			text: "",
			asked_by: "a",
			to: "humans",
			state: "open",
			task: null,
			options: ["Keep it"],
			blocking: false,
			answer: null,
			answered_by: null,
			outcome: null,
			escalated: false,
		};
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_list_questions") {
				return { project: String(request.project), questions: [question] };
			}
			return {};
		});
		render(<QaPage ctx={fake.ctx} path="questions" params={{}} search={{}} />);
		await waitFor(() => {
			expect(screen.getByRole("link", { name: /Q-1/ })).toBeTruthy();
		});
		expect(screen.getByRole("link", { name: /Q-1/ }).getAttribute("href")).toContain(
			"?project=two",
		);
	});
});
