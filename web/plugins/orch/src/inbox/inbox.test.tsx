import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JsonObject, JsonValue, RouteProps } from "@udl/ui-sdk";
import { describe, expect, it, vi } from "vitest";
import { fakeCtx } from "../testing/fake";
import { InboxPage } from "./inbox";

/** A question as `orch_inbox` sends one (28.1). */
function question(over: JsonObject = {}): JsonObject {
	return {
		key: "Q-8",
		title: "Should a task moved between agents keep its worktree?",
		text: "A task moved from deepseek-a to deepseek-b keeps its branch and its worktree.",
		asked_by: "deepseek-b",
		to: "humans",
		for_me: true,
		state: "open",
		task: "27.3",
		options: ["Keep it", "Make a new one"],
		blocking: true,
		...over,
	};
}

/** A merge row as `orch_inbox`'s merge list sends one (28.3). */
function row(number: number, over: JsonObject = {}): JsonObject {
	return {
		task: "26.4",
		feature: "26",
		title: "feat(orch): links",
		number,
		url: `https://github.com/yelrom0/udl/pull/${number}`,
		sha: "abc1234",
		state: "ready",
		blockers: [],
		merger: null,
		...over,
	};
}

/** The inbox as `orch_inbox` answers it (28.4), with 29.1's sample data. */
function inbox(over: JsonObject = {}): JsonObject {
	return {
		project: "udl",
		who: "me",
		auto_merge: true,
		merger: "claude",
		merge: {
			project: "udl",
			auto_merge: true,
			merger: "claude",
			ready: [row(41)],
			coming: [row(42, { title: "feat(orch): agent tokens", task: "27.2" })],
			held: [row(40, { title: "the 1Password vault", task: "25.11", state: "held" })],
			done: [],
		},
		questions: [
			question(),
			question({
				key: "Q-9",
				title: "Which OpenRouter key should the opencode runner use?",
				text: "",
				asked_by: "lead",
				blocking: false,
				task: null,
				options: [],
			}),
		],
		actions: [
			{
				key: "A-3",
				title: "Create the 1Password service account",
				text: "",
				when: "now",
				after: null,
				task: null,
				assignee: "user:daniel",
			},
			{
				key: "A-4",
				title: "Rotate the OpenRouter key",
				text: "",
				when: "after",
				after: "25.3",
				task: null,
				assignee: "user:daniel",
			},
			{
				key: "A-5",
				title: "Add thevault's SSH key to the hosts list",
				text: "",
				when: "later",
				after: null,
				task: null,
				assignee: "user:daniel",
			},
		],
		agents: [
			{
				name: "deepseek-a",
				title: "DeepSeek A",
				role: "implementer",
				state: "working",
				task: "29.3",
				line: "working · 29.3 the inbox",
			},
			{
				name: "claude",
				title: "Claude",
				role: "manager",
				state: "idle",
				task: null,
				line: "idle · manager",
			},
		],
		updated_at: "2026-11-23T13:30:00Z",
		...over,
	};
}

/** A page given a context whose `orch_inbox` answers `answers` in turn. */
function given(
	answers: (JsonValue | Promise<JsonValue>)[],
): RouteProps & { ctx: ReturnType<typeof fakeCtx>["ctx"] } {
	let index = 0;
	const fake = fakeCtx((name) => {
		if (name === "orch_list_projects") {
			return { projects: [{ name: "udl", title: "UDL" }] };
		}
		const answer = answers[Math.min(index, answers.length - 1)];
		index += 1;
		return answer ?? {};
	});
	return { path: "inbox", params: {}, search: {}, ctx: fake.ctx };
}

/** The page, rendered, and read once. */
async function drawn(answers: (JsonValue | Promise<JsonValue>)[] = [inbox()]): Promise<void> {
	render(<InboxPage {...given(answers)} />);
	await screen.findByRole("region", { name: "Ready to merge" });
}

/** The text of a card, by the name it is given. */
function card(name: string): HTMLElement {
	return screen.getByRole("region", { name });
}

describe("the inbox (29.3)", () => {
	it("says what it is, and where questions and to-dos are (45.42)", async () => {
		await drawn();

		expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Inbox");
		const what = screen.getByText(/^Pull requests ready to merge/);
		expect(what.textContent).toBe(
			"Pull requests ready to merge, and answers to what you asked. Questions and to-dos have pages of their own.",
		);
		const links = within(what).getAllByRole("link");
		expect(links.map((one) => [one.textContent, one.getAttribute("href")])).toEqual([
			["Questions", "/ui/p/orch/questions"],
			["to-dos", "/ui/p/orch/actions"],
		]);
	});

	it("leaves questions and to-dos out, blocking ones included (45.42)", async () => {
		await drawn();

		expect(screen.queryByText("Should a task moved between agents keep its worktree?")).toBeNull();
		expect(screen.queryByText("Which OpenRouter key should the opencode runner use?")).toBeNull();
		expect(screen.queryByText("Create the 1Password service account")).toBeNull();
		for (const name of ["Blocking", "Questions", "To action"]) {
			expect(screen.queryByRole("region", { name })).toBeNull();
		}
		expect(screen.queryAllByRole("group")).toEqual([]);
	});

	it.each([
		["me", "Mine", "All"],
		["all", "All", "Mine"],
	])("marks the button for the who the server used (%s)", async (who, marked, other) => {
		await drawn([inbox({ who })]);

		expect(screen.getByRole("button", { name: marked }).getAttribute("aria-pressed")).toBe("true");
		expect(screen.getByRole("button", { name: other }).getAttribute("aria-pressed")).toBe("false");
	});

	it("asks without who first, then each click sends its who in a new store", async () => {
		const fake = fakeCtx((_name, request) => inbox({ who: request.who ?? "me" }));
		render(<InboxPage path="inbox" params={{}} search={{}} ctx={fake.ctx} />);
		// (Not "until Reading is gone": it comes only after 150 ms, so it is absent at first too.)
		await screen.findByRole("region", { name: "Ready to merge" });

		expect(fake.calls.filter((one) => one.name === "orch_inbox").map((one) => one.request)).toEqual(
			[{ project: "udl" }],
		);
		const mine = screen.getByRole("button", { name: "Mine" });
		const all = screen.getByRole("button", { name: "All" });
		expect(mine.getAttribute("aria-pressed")).toBe("true");
		expect(all.getAttribute("aria-pressed")).toBe("false");

		fireEvent.click(all);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_inbox")).toHaveLength(2);
		});
		expect(fake.calls.filter((one) => one.name === "orch_inbox").map((one) => one.request)).toEqual(
			[{ project: "udl" }, { who: "all", project: "udl" }],
		);
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")).toBe("true");
		});
		expect(screen.getByRole("button", { name: "Mine" }).getAttribute("aria-pressed")).toBe("false");

		fireEvent.click(screen.getByRole("button", { name: "Mine" }));
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_inbox")).toHaveLength(3);
		});
		expect(fake.calls.filter((one) => one.name === "orch_inbox").map((one) => one.request)).toEqual(
			[{ project: "udl" }, { who: "all", project: "udl" }, { who: "me", project: "udl" }],
		);
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "Mine" }).getAttribute("aria-pressed")).toBe(
				"true",
			);
		});
		expect(screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")).toBe("false");
	});

	it("shows what each agent is doing: its dot, its name and the task it is on", async () => {
		await drawn();

		const strip = within(card("Agents"));
		expect(strip.getByText("deepseek-a")).toBeTruthy();
		expect(strip.getByText("working · 29.3 the inbox")).toBeTruthy();
		// (Its task is a link to the task's own page.)
		expect(strip.getByRole("link", { name: "29.3" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/29.3",
		);
		expect(strip.getByRole("img", { name: "working" })).toBeTruthy();
		expect(strip.getByRole("img", { name: "idle" })).toBeTruthy();
	});

	it("says whether auto merge is on and who the merger is, and links every PR (Q-8)", async () => {
		await drawn();

		const merge = within(card("Ready to merge"));
		expect(merge.getByText("auto merge: claude")).toBeTruthy();
		// (The chip's own name is its number, its checks' dot and the bot's mark.)
		const pull = merge.getByRole("link", { name: /#41/ });
		expect(pull.getAttribute("href")).toBe("https://github.com/yelrom0/udl/pull/41");
		expect(pull.getAttribute("target")).toBe("_blank");
		expect(pull.getAttribute("rel")).toBe("noopener noreferrer");
		// (What is coming and what is held are in the same card, each with its own reason.)
		expect(merge.getByText("feat(orch): agent tokens")).toBeTruthy();
		expect(merge.getByText("the 1Password vault")).toBeTruthy();
	});

	it("says auto merge is off when it is, and no merger", async () => {
		await drawn([
			inbox({
				auto_merge: false,
				merger: null,
				merge: {
					project: "udl",
					auto_merge: false,
					merger: null,
					ready: [],
					coming: [],
					held: [],
					done: [],
				},
			}),
		]);

		const merge = within(card("Ready to merge"));
		expect(merge.getByText("auto merge: off")).toBeTruthy();
		expect(merge.getByText("Nothing is ready to merge.")).toBeTruthy();
	});

	it("says when every model is out in the agents strip", async () => {
		const until = "2026-12-24T08:00:00Z";
		await drawn([
			inbox({
				agents: [
					{
						name: "deepseek-a",
						title: "DeepSeek A",
						role: "implementer",
						state: "limited",
						task: "29.3",
						line: "limited · 29.3 the inbox",
						current_model: "two",
						switched_from: "one",
						outages: [
							{ model: "one", until, why: "model not found", since: "2026-12-24T01:00:00Z" },
						],
						models_out_until: until,
					},
				],
			}),
		]);

		const strip = within(card("Agents"));
		expect(
			strip.getByText(`All models out until ${new Date(until).toLocaleString()}`),
		).toBeTruthy();
	});

	it("says what reading it failed with", async () => {
		const fake = fakeCtx(() => Promise.reject(new Error("udl is not answering")));
		render(<InboxPage path="inbox" params={{}} search={{}} ctx={fake.ctx} />);

		await waitFor(() => {
			expect(screen.getByRole("alert").textContent).toContain("udl is not answering");
		});
	});

	it("draws an empty inbox as an empty one: nothing to merge, and no strip", async () => {
		await drawn([
			inbox({
				questions: [],
				actions: [],
				agents: [],
				merge: {
					project: "udl",
					auto_merge: false,
					merger: null,
					ready: [],
					coming: [],
					held: [],
					done: [],
				},
			}),
		]);

		expect(within(card("Ready to merge")).getByText("Nothing is ready to merge.")).toBeTruthy();
		expect(screen.queryByRole("region", { name: "Agents" })).toBeNull();
	});

	it("falls back to an agent's title and an idle dot when it says nothing else", async () => {
		await drawn([
			inbox({
				agents: [{ name: "lead", title: "Lead", role: "manager", state: "", task: null, line: "" }],
			}),
		]);

		const strip = within(card("Agents"));
		expect(strip.getByText("Lead")).toBeTruthy();
		expect(strip.getByRole("img", { name: "idle" })).toBeTruthy();
	});

	it("says when it last read, so a page left open is not mistaken for news", async () => {
		vi.useFakeTimers();
		try {
			const now = Date.now();
			render(<InboxPage {...given([inbox({ updated_at: new Date(now).toISOString() })])} />);
			// (The store reads on a microtask, not a timer.)
			await act(async () => {});
			expect(screen.getByText("Updated 0 s ago")).toBeTruthy();

			// (It ticks: two minutes later the line says two minutes, with no read in between.)
			await act(async () => {
				await vi.advanceTimersByTimeAsync(120_000);
			});

			expect(screen.getByText("Updated 2 min ago")).toBeTruthy();
		} finally {
			vi.useRealTimers();
		}
	});
});

describe("the inbox's contents (29.14)", () => {
	it("lists its sections, each an anchor on the page", async () => {
		await drawn();
		const nav = screen.getByRole("navigation", { name: "Contents" });
		const hrefs = Array.from(nav.querySelectorAll("a")).map((one) => one.getAttribute("href"));
		expect(hrefs).toEqual(["#agents", "#merge"]);
		for (const href of hrefs) {
			expect(document.getElementById((href ?? "").slice(1))).not.toBeNull();
		}
	});

	it("keeps a card's count when the card is folded, and hides its link", async () => {
		await drawn();
		const badge = card("Ready to merge").querySelector(".badge")?.textContent ?? "";
		expect(badge).not.toBe("");
		fireEvent.click(within(card("Ready to merge")).getByRole("button", { name: "Ready to merge" }));
		const folded = card("Ready to merge");
		expect(folded.querySelector(".badge")?.textContent).toBe(badge);
		expect(within(folded).queryByRole("link", { name: "View all" })).toBeNull();
	});

	it("lists only the sections it draws: no agents, no link to them", async () => {
		await drawn([
			inbox({
				questions: [],
				agents: [],
				merge: {
					project: "udl",
					auto_merge: false,
					merger: null,
					ready: [],
					coming: [],
					held: [],
					done: [],
				},
			}),
		]);
		const nav = screen.getByRole("navigation", { name: "Contents" });
		const hrefs = Array.from(nav.querySelectorAll("a")).map((one) => one.getAttribute("href"));
		expect(hrefs).toEqual(["#merge"]);
		for (const href of hrefs) {
			expect(document.getElementById((href ?? "").slice(1))).not.toBeNull();
		}
	});

	it("shows the answers to my mentions that I have not seen yet", async () => {
		await drawn([
			inbox({
				answers: [
					{
						run: "r1",
						note: "n1",
						answer_note: "n2",
						project: "udl",
						owner_kind: "task",
						owner_key: "66.2",
						name: "Opus",
						at: "2026-11-24T01:00:00Z",
					},
					{
						run: "r2",
						note: "n3",
						answer_note: "n4",
						project: "udl",
						owner_kind: "action",
						owner_key: "A-1",
						name: "Sonnet",
						at: "2026-11-24T01:00:00Z",
					},
					{
						run: "r3",
						note: "n5",
						answer_note: "n6",
						project: "udl",
						owner_kind: "question",
						owner_key: "Q-3",
						name: "Haiku",
						at: "2026-11-24T01:00:00Z",
					},
				],
			}),
		]);
		const section = screen.getByRole("region", { name: "Answers" });
		expect(section.textContent).toContain("Opus answered on");
		expect(section.textContent).toContain("66.2");
		expect(section.textContent).toContain("Sonnet answered on");
		expect(section.textContent).toContain("A-1");
		expect(within(section).getByRole("link", { name: "Q-3" }).getAttribute("href")).toBe(
			"/ui/p/orch/questions/Q-3",
		);
	});
});
