import { act, fireEvent, render, screen, within } from "@testing-library/react";
import type { JsonObject, JsonValue } from "@udl/ui-sdk";
import { describe, expect, it } from "vitest";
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

	it("keeps what an agent is asked apart: it isn't counted, pinned or answered here", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_list_questions") {
				return listed(
					question({ key: "Q-13", title: "The session failed", asked_by: "trial", to: "claude" }),
				);
			}
			throw new Error(`unexpected call ${name}`);
		});

		await act(async () => {
			render(<QaPage {...props} ctx={fake.ctx} />);
			await settle();
		});

		expect(screen.getByText("0 open")).toBeTruthy();
		expect(screen.getByText("· 0 blocking · 0 answered")).toBeTruthy();
		expect(screen.queryByRole("region", { name: "Blocking" })).toBeNull();
		expect(screen.getByText("Nothing is being asked.")).toBeTruthy();
		const agents = screen.getByRole("region", { name: "Between agents" });
		const title = within(agents).getByRole("link", { name: "The session failed" });
		expect(title.getAttribute("href")).toContain("/questions/Q-13");
		expect(within(agents).getByText("trial waits for an answer from claude")).toBeTruthy();
		expect(within(agents).queryByRole("button", { name: "Keep it" })).toBeNull();
		expect(within(agents).queryByText("BLOCKING")).toBeNull();
	});

	it("has no card for agents when none of them is asked anything", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_list_questions") {
				return listed(question(), question({ key: "Q-5", to: "claude", state: "closed" }));
			}
			throw new Error(`unexpected call ${name}`);
		});

		await act(async () => {
			render(<QaPage {...props} ctx={fake.ctx} />);
			await settle();
		});

		expect(screen.queryByRole("region", { name: "Between agents" })).toBeNull();
		expect(screen.getByText("1 open")).toBeTruthy();
	});

	it("answers in one click, and the question leaves after the read", async () => {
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
		// (The blocking card has gone: the question is answered.)
		expect(screen.queryByRole("region", { name: "Blocking" })).toBeNull();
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

	it("says an answer is on its way, and takes no second click until the list is read again", async () => {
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

		// (The answer lands, and the read that says so is still out.)
		await act(async () => {
			settleAnswer({});
			await settle();
		});
		const keep = screen.getByRole<HTMLButtonElement>("button", { name: "Keep it" });
		expect(keep.disabled).toBe(true);
		fireEvent.click(keep);
		expect(fake.calls.filter((one) => one.name === "orch_answer")).toHaveLength(1);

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
