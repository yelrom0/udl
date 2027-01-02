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

function emptyInbox(project: string): JsonObject {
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
	};
}

/** udl with two projects here (`one`, `two`), and what waits in each workspace. */
function udl(waiting: Readonly<Record<string, JsonObject[] | "fails">>): Fake {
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
			return emptyInbox(String(request.project));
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
			default: [
				line("merge", "1.1", "one", { task: "1.1" }),
				line("merge", "1.2", "two", { task: "1.2" }),
			],
			beta: [line("answer", "3.1", "one", { owner_kind: "task", since: "2027-01-01T08:00:00Z" })],
		});
		open(fake);
		expect(await elsewhere()).toEqual([
			"/ui/w/beta/p/orch/tasks/3.1?project=one",
			"/ui/w/default/p/orch/merge?project=two#merge-1.2",
		]);
		const card = within(screen.getByRole("region", { name: CARD }));
		expect(card.getByText("2")).toBeTruthy();
		expect(card.getByText("beta › one")).toBeTruthy();
		expect(card.getByText("default › two")).toBeTruthy();
	});

	it("opens a line in its own workspace with its project chosen", async () => {
		const fake = udl({ default: [], beta: [line("merge", "4.1", "three", { task: "4.1" })] });
		open(fake);
		await elsewhere();
		const card = within(screen.getByRole("region", { name: CARD }));
		fireEvent.click(card.getByRole("link"));
		expect(localStorage.getItem("udl.orch.project:beta")).toBe("three");
	});

	it("draws no card when nothing waits elsewhere", async () => {
		const fake = udl({ default: [line("question", "Q-1", "one")] });
		open(fake);
		await screen.findByLabelText("1 question waits for an answer");
		await screen.findByRole("region", { name: "Ready to merge" });
		expect(screen.queryByRole("region", { name: CARD })).toBeNull();
	});

	it("leaves the other projects' questions and to-dos out of the inbox (45.42)", async () => {
		const fake = udl({
			default: [line("question", "Q-2", "two", { blocking: true }), line("action", "A-2", "two")],
		});
		open(fake);
		await screen.findByLabelText("1 question waits for an answer");
		await screen.findByRole("region", { name: "Ready to merge" });
		expect(screen.queryByRole("region", { name: CARD })).toBeNull();
	});

	it("follows the project that is chosen, without a reload", async () => {
		const fake = udl({
			default: [
				line("merge", "1.1", "one", { task: "1.1" }),
				line("merge", "1.2", "two", { task: "1.2" }),
			],
		});
		open(fake);
		expect(await elsewhere()).toEqual(["/ui/w/default/p/orch/merge?project=two#merge-1.2"]);
		act(() => {
			chooseProject("two");
		});
		await waitFor(async () => {
			expect(await elsewhere()).toEqual(["/ui/w/default/p/orch/merge?project=one#merge-1.1"]);
		});
	});

	it.each([
		[5, 5, null],
		[6, 5, "Show 1 more"],
		[30, 5, "Show 25 more"],
	])("of %i lines it shows %i at first", async (count, shown, more) => {
		const lines = Array.from({ length: count }, (_, index) =>
			line("merge", `1.${index}`, "two", { task: `1.${index}` }),
		);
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
		const fake = udl({ default: [line("merge", "1.2", "two", { task: "1.2" })], beta: [] });
		open(fake);
		await elsewhere();
		const reads = fake.calls.filter((one) => one.name === "orch_waiting");
		expect(reads.map((one) => one.workspace)).toEqual(["default", "beta"]);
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
		["the inbox the pulls and the answers", InboxPage, "inbox", ["1.2", "3.1"]],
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

describe("45.57 chats that ask for permission, on the inbox", () => {
	const ASKING = "Chats that ask for permission";
	const asks = line("permission", "0b9a1f8e-4d4a-4f0e-9b2a-6f8d3c2e1a90", "", {
		title: "A chat asks to use Bash: The night report",
		blocking: true,
	});

	it("lists those of every workspace in a card of their own, this one's too", async () => {
		const fake = udl({
			default: [asks, line("merge", "1.1", "two")],
			other: [{ ...asks, title: "A chat asks to use Edit", key: "1c9a1f8e" }],
		});
		open(fake);

		const card = within(await screen.findByRole("region", { name: ASKING }));
		expect(card.getAllByRole("link")).toHaveLength(2);
		expect(card.getByText("A chat asks to use Bash: The night report")).toBeTruthy();
		// (They are not a project's: the card of the other projects keeps to its own.)
		const others = within(screen.getByRole("region", { name: CARD }));
		expect(others.getAllByRole("link")).toHaveLength(1);
		expect(
			within(screen.getByRole("navigation", { name: "Contents" })).getByText(ASKING),
		).toBeTruthy();
	});

	it("draws no card when no chat asks", async () => {
		open(udl({ default: [line("merge", "1.1", "two")] }));
		await screen.findByRole("region", { name: CARD });
		expect(screen.queryByText(ASKING)).toBeNull();
	});
});
