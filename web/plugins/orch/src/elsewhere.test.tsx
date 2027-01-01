/**
 * What waits in the other projects, on the pages that list one project (45.41): a card above
 * their own lists, filled by what the bell has read, each line a link into its own workspace and
 * project.
 */

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JsonObject, RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Bell } from "./bell";
import { InboxPage } from "./inbox/inbox";
import { ActionsPageView, MergePageView } from "./merge/page";
import { QaPage } from "./qa/qa";
import { chooseProject } from "./stores/project";
import { type Fake, fakeCtx } from "./testing/fake";

const CARD = "In your other projects";

function line(kind: string, key: string, project: string, over: JsonObject = {}): JsonObject {
	return { kind, key, title: `${kind} ${key}`, project, blocking: false, since: null, ...over };
}

function emptyInbox(project: string, over: JsonObject = {}): JsonObject {
	return {
		project,
		who: "me",
		auto_merge: false,
		merger: "",
		merge: { project, auto_merge: false, merger: "", ready: [], coming: [], held: [], done: [] },
		questions: [],
		actions: [],
		agents: [],
		updated_at: "2027-01-01T08:30:00Z",
		...over,
	};
}

/** udl with two projects here (`one`, `two`), and what waits in each workspace. */
function udl(
	waiting: Readonly<Record<string, JsonObject[] | "fails">>,
	own: JsonObject = {},
): Fake {
	vi.stubGlobal(
		"fetch",
		vi.fn(
			async () =>
				new Response(JSON.stringify({ workspaces: Object.keys(waiting) }), { status: 200 }),
		),
	);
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
			return emptyInbox(String(request.project), own);
		}
		if (name === "orch_list_questions") {
			return { project: String(request.project), questions: [] };
		}
		return {};
	});
	fake.ctx.callIn = async (workspace, name) => {
		fake.calls.push({ name, request: {}, workspace });
		const lines = waiting[workspace];
		if (lines === undefined || lines === "fails") {
			throw new Error("connection refused");
		}
		return { lines };
	};
	return fake;
}

function open(fake: Fake, Shown: Component<RouteProps> = InboxPage, path = "inbox"): void {
	render(
		<>
			<Bell ctx={fake.ctx} />
			<Shown ctx={fake.ctx} path={path} params={{}} search={{}} />
		</>,
	);
}

/** The links in the card, by what they open. */
async function elsewhere(): Promise<(string | null)[]> {
	const card = within(await screen.findByRole("region", { name: CARD }));
	return card.getAllByRole("link").map((one) => one.getAttribute("href"));
}

beforeEach(() => {
	localStorage.clear();
	window.history.replaceState(null, "", "/ui/");
	chooseProject("one");
});

afterEach(() => {
	vi.unstubAllGlobals();
});

describe("what waits in the other projects (45.41)", () => {
	it("lists another project's and another workspace's, and not the open project's", async () => {
		const fake = udl({
			default: [line("question", "Q-1", "one"), line("question", "Q-2", "two")],
			beta: [line("action", "A-1", "one", { blocking: true })],
		});
		open(fake);
		expect(await elsewhere()).toEqual([
			"/ui/w/beta/p/orch/actions?project=one#A-1",
			"/ui/w/default/p/orch/questions/Q-2?project=two",
		]);
		const card = within(screen.getByRole("region", { name: CARD }));
		expect(card.getByText("2")).toBeTruthy();
		expect(card.getByText("beta › one")).toBeTruthy();
		expect(card.getByText("default › two")).toBeTruthy();
	});

	it("opens a line in its own workspace with its project chosen", async () => {
		const fake = udl({ default: [], beta: [line("question", "Q-4", "three")] });
		open(fake);
		await elsewhere();
		const card = within(screen.getByRole("region", { name: CARD }));
		fireEvent.click(card.getByRole("link"));
		expect(localStorage.getItem("udl.orch.project:beta")).toBe("three");
	});

	it("draws no card when nothing waits elsewhere", async () => {
		const fake = udl({ default: [line("question", "Q-1", "one")] });
		open(fake);
		await screen.findByLabelText("1 thing waits on you");
		await screen.findByRole("region", { name: "To action" });
		expect(screen.queryByRole("region", { name: CARD })).toBeNull();
	});

	it("follows the project that is chosen, without a reload", async () => {
		const fake = udl({ default: [line("question", "Q-1", "one"), line("action", "A-2", "two")] });
		open(fake);
		expect(await elsewhere()).toEqual(["/ui/w/default/p/orch/actions?project=two#A-2"]);
		act(() => {
			chooseProject("two");
		});
		await waitFor(async () => {
			expect(await elsewhere()).toEqual(["/ui/w/default/p/orch/questions/Q-1?project=one"]);
		});
	});

	it.each([
		[5, 5, null],
		[6, 5, "Show 1 more"],
		[30, 5, "Show 25 more"],
	])("of %i lines it shows %i at first", async (count, shown, more) => {
		const lines = Array.from({ length: count }, (_, index) => line("action", `A-${index}`, "two"));
		open(udl({ default: lines }));
		expect(await elsewhere()).toHaveLength(shown);
		const card = within(screen.getByRole("region", { name: CARD }));
		if (more === null) {
			expect(card.queryByRole("button", { name: /^Show/ })).toBeNull();
			return;
		}
		fireEvent.click(card.getByRole("button", { name: more }));
		expect(await elsewhere()).toHaveLength(count);
		fireEvent.click(card.getByRole("button", { name: "Show fewer" }));
		expect(await elsewhere()).toHaveLength(shown);
	});

	it("says which workspace couldn't be read, also when nothing else waits", async () => {
		open(udl({ default: [], broken: "fails" }));
		const card = within(await screen.findByRole("region", { name: CARD }));
		expect(card.getByText("broken couldn't be read")).toBeTruthy();
		expect(card.queryByRole("link")).toBeNull();
	});

	it("reads nothing itself: the bell's answer serves the page too", async () => {
		const fake = udl({ default: [line("question", "Q-2", "two")], beta: [] });
		open(fake);
		await elsewhere();
		const reads = fake.calls.filter((one) => one.name === "orch_waiting");
		expect(reads.map((one) => one.workspace)).toEqual(["default", "beta"]);
	});

	it("keeps the open project's blocking question above it", async () => {
		const blocking = {
			key: "Q-9",
			title: "Which way?",
			text: "",
			asked_by: "",
			to: "humans",
			state: "open",
			task: null,
			options: [],
			blocking: true,
			answer: null,
			answered_by: null,
			outcome: null,
			escalated: false,
		};
		open(udl({ default: [line("action", "A-2", "two")] }, { questions: [blocking] }));
		const card = await screen.findByRole("region", { name: CARD });
		const pinned = screen.getByRole("region", { name: "Blocking" });
		expect(pinned.compareDocumentPosition(card)).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
	});
});

describe("each page lists its own kinds from the other projects", () => {
	const ALL = {
		default: [
			line("question", "Q-2", "two"),
			line("action", "A-2", "two"),
			line("merge", "1.2", "two", { task: "1.2" }),
			line("answer", "3.1", "two", { owner_kind: "task" }),
		],
	};

	it.each<[string, Component<RouteProps>, string, string[]]>([
		["the inbox every kind", InboxPage, "inbox", ["Q-2", "A-2", "1.2", "3.1"]],
		["Q&A the questions", QaPage, "questions", ["Q-2"]],
		["To action the to-dos", ActionsPageView, "actions", ["A-2"]],
		["Ready to merge the pulls and the to-dos", MergePageView, "merge", ["A-2", "1.2"]],
	])("%s", async (_, Shown, path, keys) => {
		open(udl(ALL), Shown, path);
		await elsewhere();
		const card = within(screen.getByRole("region", { name: CARD }));
		expect(
			card.getAllByRole("link").map((one) => one.querySelector(".font-mono")?.textContent),
		).toEqual(keys);
	});

	it("draws no card on a page whose kind waits nowhere else", async () => {
		open(udl({ default: [line("action", "A-2", "two")] }), QaPage, "questions");
		await screen.findByLabelText("1 thing for you to do");
		await screen.findByText("0 open");
		expect(screen.queryByRole("region", { name: CARD })).toBeNull();
	});
});
