import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { JsonObject } from "@udl/ui-sdk";
import { beforeEach, describe, expect, it } from "vitest";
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
	it("bell asks with the chosen project", async () => {
		chooseProject("two");
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_inbox") {
				return emptyInbox(String(request.project));
			}
			return {};
		});
		const { Bell } = await import("./bell");
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_inbox")).toBe(true);
		});
		expect(fake.calls.find((one) => one.name === "orch_inbox")?.request.project).toBe("two");
	});

	it("a question page whose project changed opens the Q&A list for the new project", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return PROJECTS;
			}
			if (name === "orch_get_question") {
				throw new Error("no such question");
			}
			return {};
		});
		const { QuestionPageView } = await import("./qa/page");
		render(<QuestionPageView ctx={fake.ctx} questionKey="Q-1" search={{ project: "two" }} />);
		await waitFor(() => {
			expect(fake.navigations).toContain("/p/orch/questions?project=two");
		});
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
