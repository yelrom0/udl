import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { JsonObject, JsonValue } from "@udl/ui-sdk";
import { describe, expect, it, vi } from "vitest";
import { fakeCtx, settle } from "../testing/fake";
import { QaPage } from "./qa";

/** A question as `orch_list_questions` sends one (28.1). */
function question(over: JsonObject = {}): JsonObject {
	return {
		key: "Q-8",
		project: "udl",
		title: "Should a task moved between agents keep its worktree?",
		text: "A task moved from deepseek-a to deepseek-b keeps its branch and its worktree.",
		asked_by: "deepseek-b",
		to: "humans",
		for_me: true,
		state: "open",
		task: "27.3",
		options: ["Keep it", "Make a new one"],
		blocking: true,
		answer: null,
		answered_by: null,
		outcome: null,
		escalated: false,
		...over,
	};
}

/** What `orch_list_questions` answers with. */
function listed(...questions: JsonObject[]): JsonObject {
	return { project: "udl", questions };
}

/** A route's props, as the shell gives them. */
const props = { path: "questions", params: {}, search: {} };

/** A udl that keeps what is answered and taken back. `refuse` makes it refuse the next undo. */
function withAnswers(
	...asked: JsonObject[]
): ReturnType<typeof fakeCtx> & { refuse: string | null } {
	const kept = new Map(asked.map((one) => [String(one.key), one]));
	const change = (key: JsonValue | undefined, over: JsonObject): JsonObject => {
		const changed = { ...kept.get(String(key)), ...over };
		kept.set(String(key), changed);
		return changed;
	};
	const fake = Object.assign(
		fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_list_questions") {
				return listed(...kept.values());
			}
			if (name === "orch_answer") {
				return change(request.key, {
					state: "answered",
					answer: request.answer ?? null,
					answered_by: "user:claude",
				});
			}
			if (name === "orch_undo_answer") {
				if (fake.refuse !== null) {
					throw new Error(fake.refuse);
				}
				return change(request.key, { state: "open", answer: null, answered_by: null });
			}
			throw new Error(`unexpected call ${name}`);
		}),
		{ refuse: null as string | null },
	);
	return fake;
}

/** The page, drawn and read. */
async function open(fake: ReturnType<typeof fakeCtx>): Promise<void> {
	await act(async () => {
		render(<QaPage {...props} ctx={fake.ctx} />);
		await settle();
	});
}

/** A pointer's click on the button called `name`, and what comes of it. */
async function click(name: string): Promise<void> {
	await act(async () => {
		fireEvent.click(screen.getByRole("button", { name }), { detail: 1 });
		await settle();
	});
}

/** What the screen reader's line says now. */
const told = (): (string | null)[] => screen.getAllByRole("status").map((one) => one.textContent);

describe("the Q&A page (29.7)", () => {
	it("says what is being asked, blocking first, and what was answered", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_list_questions") {
				return listed(
					question({ key: "Q-9", title: "Which key?", blocking: false, task: null, options: [] }),
					question(),
					question({
						key: "Q-7",
						title: "Which colour?",
						state: "answered",
						answer: "The first one",
						answered_by: "user:claude",
						blocking: false,
					}),
				);
			}
			throw new Error(`unexpected call ${name}`);
		});

		await act(async () => {
			render(<QaPage {...props} ctx={fake.ctx} />);
			await settle();
		});

		// (The blocking one is pinned on its own, the rest in the "Being asked" card, and the
		// answered one under them with what was decided.)
		expect(screen.getByRole("region", { name: "Blocking" })).toBeTruthy();
		const asked = screen.getByRole("region", { name: "Being asked" });
		expect(within(asked).getByText("Which key?")).toBeTruthy();
		const answered = screen.getByRole("region", { name: "Answered" });
		expect(within(answered).getByText("Which colour?")).toBeTruthy();
		expect(within(answered).getByText(/user:claude:/)).toBeTruthy();
		expect(within(answered).getByText("The first one")).toBeTruthy();
		// (And the count says what there is, so a page left open is not read as nothing new.)
		expect(screen.getByText("2 open")).toBeTruthy();
	});

	/** A udl that lists these questions. */
	const listing = (...asked: JsonObject[]) =>
		fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_list_questions") {
				return listed(...asked);
			}
			throw new Error(`unexpected call ${name}`);
		});

	it("starts with what is asked of its reader, and has the others' under All (45.55)", async () => {
		const fake = listing(
			question({ key: "Q-5", title: "Which floor?", to: "group:floor", blocking: false }),
			question({
				key: "Q-13",
				title: "The session failed",
				asked_by: "trial",
				to: "claude",
				for_me: false,
			}),
			question({
				key: "Q-4",
				title: "What was kim asked?",
				state: "answered",
				to: "user:kim",
				for_me: false,
			}),
		);
		await open(fake);

		expect(screen.getByRole("button", { name: "Mine" }).getAttribute("aria-pressed")).toBe("true");
		expect(screen.getByText("1 open")).toBeTruthy();
		expect(screen.getByText("· 0 blocking · 0 answered")).toBeTruthy();
		const asked = screen.getByRole("region", { name: "Being asked" });
		expect(within(asked).getByText("for group floor")).toBeTruthy();
		expect(screen.queryByText("The session failed")).toBeNull();
		expect(screen.queryByText("What was kim asked?")).toBeNull();

		await click("All");

		expect(screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")).toBe("true");
		// (Still only what its reader is asked is counted, pinned and answered here.)
		expect(screen.getByText("1 open")).toBeTruthy();
		expect(screen.queryByRole("region", { name: "Blocking" })).toBeNull();
		const others = screen.getByRole("region", { name: "Asked of others" });
		const title = within(others).getByRole("link", { name: "The session failed" });
		expect(title.getAttribute("href")).toContain("/questions/Q-13");
		expect(within(others).getByText("trial waits for an answer from claude")).toBeTruthy();
		expect(within(others).queryByRole("button", { name: "Keep it" })).toBeNull();
		expect(within(others).queryByText("BLOCKING")).toBeNull();
		const answered = screen.getByRole("region", { name: "Answered" });
		expect(within(answered).getByText("What was kim asked?")).toBeTruthy();
		// (The one list has both: choosing asks udl nothing.)
		expect(fake.calls.filter((one) => one.name === "orch_list_questions")).toHaveLength(1);
	});

	it("has no card for others when none of them is asked anything", async () => {
		await open(listing(question(), question({ key: "Q-5", for_me: false, state: "closed" })));
		await click("All");

		expect(screen.queryByRole("region", { name: "Asked of others" })).toBeNull();
		expect(screen.getByText("1 open")).toBeTruthy();
	});

	it("says when whoever was asked isn't here any more (45.55)", async () => {
		await open(listing(question({ to: "user:kim", returned: true })));

		expect(screen.getByText("for anyone: kim isn't here any more")).toBeTruthy();
	});

	it("answers in one click: the question stays where it is, says so and offers Undo (45.45)", async () => {
		// (The answer is kept, so the read after it sees the question answered: what the page
		// draws is what udl would say next.)
		let answered = false;
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_list_questions") {
				return listed(
					answered
						? question({ state: "answered", answer: "Keep it", answered_by: "user:claude" })
						: question(),
				);
			}
			if (name === "orch_answer") {
				answered = true;
				return question({ state: "answered", answer: "Keep it", answered_by: "user:claude" });
			}
			throw new Error(`unexpected call ${name}`);
		});
		await act(async () => {
			render(<QaPage {...props} ctx={fake.ctx} />);
			await settle();
		});

		await act(async () => {
			fireEvent.click(screen.getByRole("button", { name: "Keep it" }));
			await settle();
		});

		const called = fake.calls.find((one) => one.name === "orch_answer");
		expect(called?.request).toEqual({ project: "udl", key: "Q-8", answer: "Keep it" });
		// (Not blocking any more, and not among the answered ones yet: it is said once.)
		expect(screen.queryByRole("region", { name: "Blocking" })).toBeNull();
		const title = screen.getByText("Should a task moved between agents keep its worktree?");
		const row = title.closest("section");
		expect(row?.textContent).toContain("Answered: Keep it");
		expect(screen.getByRole("button", { name: "Undo" })).toBeTruthy();
		expect(screen.getByText("0 open")).toBeTruthy();
		expect(screen.getByText("· 0 blocking · 1 answered")).toBeTruthy();
		expect(told()).toContain("Q-8 is answered. Undo is available.");
	});

	it("lists the question among the answered ones when its time is over (45.45)", async () => {
		const fake = withAnswers(
			question({ blocking: false }),
			question({ key: "Q-9", title: "And?", blocking: false, options: ["Yes"] }),
		);
		await open(fake);
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		try {
			await act(async () => {
				fireEvent.click(screen.getByRole("button", { name: "Keep it" }), { detail: 1 });
				await vi.advanceTimersByTimeAsync(0);
			});
			expect(screen.getByRole("button", { name: "Undo" })).toBeTruthy();

			await act(async () => {
				await vi.advanceTimersByTimeAsync(10_000);
			});
			await act(async () => {
				await vi.advanceTimersByTimeAsync(400);
			});
		} finally {
			vi.useRealTimers();
		}

		expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
		const answered = screen.getByRole("region", { name: "Answered" });
		expect(
			within(answered).getByText("Should a task moved between agents keep its worktree?"),
		).toBeTruthy();
		expect(screen.getByText("1 open")).toBeTruthy();
	});

	it("takes an answer back: the question is asked again, with its options (45.45)", async () => {
		const fake = withAnswers(question());
		await open(fake);
		await click("Keep it");

		await click("Undo");

		expect(fake.calls.find((one) => one.name === "orch_undo_answer")?.request).toEqual({
			project: "udl",
			key: "Q-8",
		});
		expect(screen.getByRole("region", { name: "Blocking" })).toBeTruthy();
		const keep = screen.getByRole<HTMLButtonElement>("button", { name: "Keep it" });
		expect(keep.disabled).toBe(false);
		expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
		expect(screen.getByText("1 open")).toBeTruthy();
		expect(told()).toContain("Q-8 is open again.");
	});

	it("gives Undo the focus after an answer by keyboard, and leaves it alone after a click (45.45)", async () => {
		const fake = withAnswers(question(), question({ key: "Q-9", title: "And?", options: ["Yes"] }));
		await open(fake);

		await click("Keep it");
		expect(document.activeElement).toBe(document.body);

		await act(async () => {
			fireEvent.click(screen.getByRole("button", { name: "Yes" }), { detail: 0 });
			await settle();
		});
		expect(document.activeElement?.textContent).toBe("Undo");
		expect(document.activeElement?.closest("section")?.id).toBe("Q-9");
	});

	it("says why an answer couldn't be taken back, and keeps the row (45.45)", async () => {
		const fake = withAnswers(question());
		await open(fake);
		await click("Keep it");
		fake.refuse = "'Q-8' isn't answered: it is closed";

		await click("Undo");

		expect(screen.getByRole("alert").textContent).toContain("it is closed");
		expect(screen.getByRole<HTMLButtonElement>("button", { name: "Undo" }).disabled).toBe(false);
	});

	it("counts what was just answered, and doesn't say that nothing was (45.45)", async () => {
		const fake = withAnswers(question());
		await open(fake);
		const answered = screen.getByRole("region", { name: "Answered" });
		expect(within(answered).getByText("Nothing has been answered yet.")).toBeTruthy();

		await click("Keep it");

		expect(screen.getByText(/· 1 answered/)).toBeTruthy();
		expect(within(answered).getByText("Nothing else has been answered yet.")).toBeTruthy();
		expect(within(answered).queryByText("Nothing has been answered yet.")).toBeNull();
	});

	it("gives each answer its own Undo, and others can be answered meanwhile (45.45)", async () => {
		const fake = withAnswers(
			question({ blocking: false, options: ["One"] }),
			question({ key: "Q-9", title: "And this?", blocking: false, options: ["Two"] }),
			question({ key: "Q-10", title: "And that?", blocking: false, options: ["Three"] }),
		);
		await open(fake);

		await click("One");
		await click("Two");

		expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(2);
		// (In the order they were asked, each in its place.)
		const asked = screen.getByRole("region", { name: "Being asked" });
		expect(
			within(asked)
				.getAllByRole("listitem")
				.map((one) => one.id),
		).toEqual(["Q-8", "Q-9", ""]);
		expect(screen.getByRole("button", { name: "Three" })).toBeTruthy();
		expect(within(asked).queryByText("Nothing else is waiting.")).toBeNull();
	});

	it("keeps a refusal and says it, rather than answering", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_list_questions") {
				return listed(question());
			}
			if (name === "orch_answer") {
				throw new Error("Q-8 is not yours to answer");
			}
			throw new Error(`unexpected call ${name}`);
		});
		await act(async () => {
			render(<QaPage {...props} ctx={fake.ctx} />);
			await settle();
		});

		await act(async () => {
			fireEvent.click(screen.getByRole("button", { name: "Make a new one" }));
			await settle();
		});

		expect(screen.getByRole("alert").textContent).toContain("not yours to answer");
		// (It is still being asked: the refusal is not an answer.)
		expect(screen.getByRole("region", { name: "Blocking" })).toBeTruthy();
	});

	it("says an answer is on its way, and offers no second one before the list is read again", async () => {
		let settleAnswer: (value: JsonValue) => void = () => {};
		const held = new Promise<JsonValue>((resolve) => {
			settleAnswer = resolve;
		});
		let settleRead: (value: JsonValue) => void = () => {};
		const heldRead = new Promise<JsonValue>((resolve) => {
			settleRead = resolve;
		});
		let reads = 0;
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_answer") {
				return held;
			}
			reads += 1;
			return reads === 1 ? listed(question()) : heldRead;
		});
		render(<QaPage {...props} ctx={fake.ctx} />);
		fireEvent.click(await screen.findByRole("button", { name: "Keep it" }));
		expect(await screen.findByText("Answering…")).toBeTruthy();
		const keep = screen.getByRole<HTMLButtonElement>("button", { name: "Keep it" });
		expect(keep.disabled).toBe(true);
		fireEvent.click(keep);
		expect(fake.calls.filter((one) => one.name === "orch_answer")).toHaveLength(1);

		// (The answer lands, and the read that says so is still out.)
		await act(async () => {
			settleAnswer({});
			await settle();
		});
		expect(screen.queryByRole("button", { name: "Keep it" })).toBeNull();
		expect(screen.getByRole("button", { name: "Undo" })).toBeTruthy();

		await act(async () => {
			settleRead(listed());
			await settle();
		});
		expect(screen.queryByText("Answering…")).toBeNull();
		expect(screen.queryByRole("button", { name: "Keep it" })).toBeNull();
	});

	it("keeps each question's own answer in flight: one finishing leaves the other waiting", async () => {
		const settleOne = new Map<string, (value: JsonValue) => void>();
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_answer") {
				return new Promise<JsonValue>((resolve) => {
					settleOne.set(String(request.key), resolve);
				});
			}
			return listed(question(), question({ key: "Q-11", title: "And this?", options: ["Yes"] }));
		});
		render(<QaPage {...props} ctx={fake.ctx} />);
		fireEvent.click(await screen.findByRole("button", { name: "Keep it" }));
		fireEvent.click(screen.getByRole("button", { name: "Yes" }));
		expect(screen.getAllByText("Answering…")).toHaveLength(2);

		await act(async () => {
			settleOne.get("Q-8")?.({});
			await settle();
		});
		expect(screen.getAllByText("Answering…")).toHaveLength(1);
		expect(screen.getByRole<HTMLButtonElement>("button", { name: "Yes" }).disabled).toBe(true);

		await act(async () => {
			settleOne.get("Q-11")?.({});
			await settle();
		});
		expect(screen.queryByText("Answering…")).toBeNull();
	});

	it("draws a blocking question's text as a three-line markdown preview, and links its task", async () => {
		const text = ["- first item", "- second item", "", "```sh", "$ udl serve", "```"].join("\n");
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: listed(question({ text })),
		);
		render(<QaPage {...props} ctx={fake.ctx} />);

		const pinned = await screen.findByRole("region", { name: "Blocking" });
		expect(pinned.querySelector("ul li")?.textContent).toContain("first item");
		expect(pinned.querySelector(".udl-md-lines-3")).not.toBeNull();
		expect(pinned.querySelector(".udl-code-command")).toBeNull();
		expect(within(pinned).getByText("asked by deepseek-b")).toBeTruthy();
		expect(within(pinned).getByRole("link", { name: "27.3" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/27.3",
		);
	});

	it("says a question once when its text is its title, and nothing about who asked when nobody is named", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: listed(
						question({ title: "The build is broken", text: "The build is broken" }),
						question({
							key: "Q-10",
							title: "Anything?",
							text: "",
							asked_by: "",
							task: null,
							blocking: false,
							options: [],
						}),
					),
		);
		render(<QaPage {...props} ctx={fake.ctx} />);

		const pinned = within(await screen.findByRole("region", { name: "Blocking" }));
		expect(pinned.getAllByText("The build is broken")).toHaveLength(1);
		const rest = within(screen.getByRole("region", { name: "Being asked" }));
		expect(rest.queryByText(/asked by/)).toBeNull();
		// (It offers no options, so its title and its thread are the way to an answer.)
		expect(rest.getByRole("link", { name: "Anything?" }).getAttribute("href")).toBe(
			"/ui/p/orch/questions/Q-10",
		);
	});

	it("sends a blocking question without options to its thread", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: listed(question({ options: [] })),
		);
		render(<QaPage {...props} ctx={fake.ctx} />);
		const pinned = within(await screen.findByRole("region", { name: "Blocking" }));
		expect(pinned.queryByRole("button")).toBeNull();
		expect(pinned.getByRole("link", { name: "Open thread" }).getAttribute("href")).toBe(
			"/ui/p/orch/questions/Q-8",
		);
	});

	it("reads again when a question is asked or answered (28.5's events)", async () => {
		const fake = fakeCtx(() => listed());
		await act(async () => {
			render(<QaPage {...props} ctx={fake.ctx} />);
			await settle();
		});
		const before = fake.calls.filter((one) => one.name === "orch_list_questions").length;

		await act(async () => {
			fake.emitChange("orch_question", "project:udl");
			await settle();
		});

		expect(fake.calls.filter((one) => one.name === "orch_list_questions").length).toBe(before + 1);
	});

	it("says it is reading, until the questions are read", () => {
		// (A read that never lands: the page must not say "0 open" as if nothing were asked.)
		const fake = fakeCtx(() => new Promise(() => {}));

		render(<QaPage {...props} ctx={fake.ctx} />);

		expect(screen.getByText("Reading what is being asked…")).toBeTruthy();
		expect(screen.queryByText("0 open")).toBeNull();
	});

	it("says what reading them failed with", async () => {
		const fake = fakeCtx(() => {
			throw new Error("the database is closed");
		});

		await act(async () => {
			render(<QaPage {...props} ctx={fake.ctx} />);
			await settle();
		});

		expect(screen.getByRole("alert").textContent).toContain("the database is closed");
	});
});
