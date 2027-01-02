/**
 * ------------------
 * - merge.test.tsx -
 * ------------------
 *
 * Ready to merge, and To action (29.8): the merge list as the inbox sends it, the project's auto
 * merge said, and what only a person can do. The merge is udl's — the page asks which pull it is,
 * then calls `orch_merge` with the head the row was listed at; a refusal is said, not swallowed.
 */

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JsonObject } from "@udl/ui-sdk";
import { afterEach, describe, expect, it, vi } from "vitest";
import { type Action, type MergeList, type MergeRow, mergeListOf, type PullThread } from "../model";
import { fakeCtx } from "../testing/fake";
import { Actions } from "./actions";
import { Merge } from "./merge";
import { ActionsPageView } from "./page";

afterEach(() => {
	window.history.replaceState({}, "", "/");
	Reflect.deleteProperty(Element.prototype, "scrollIntoView");
});

/** A merge list, as `orch_inbox` sends one. */
function list(extra: Partial<MergeList> = {}): MergeList {
	return {
		project: "udl",
		auto_merge: false,
		merger: null,
		ready: [],
		coming: [],
		held: [],
		done: [],
		...extra,
	};
}

/** A row of the list. */
function row(number: number, extra: Partial<MergeRow> = {}): MergeRow {
	return {
		project: "udl",
		task: `29.${number}`,
		feature: "29",
		title: `Task ${number}`,
		number,
		repo: "yelrom0/udl",
		url: `https://github.com/yelrom0/udl/pull/${number}`,
		sha: "0123456789abcdef",
		checks: "pass",
		review: "approve",
		merged_by: "",
		state: "ready",
		blockers: [],
		threads: [],
		followed: [],
		merger: null,
		guard_files: [],
		...extra,
	};
}

/** An open review thread of a pull, answered unless it says otherwise. */
function thread(extra: Partial<PullThread> = {}): PullThread {
	return {
		id: "PRRT_1",
		path: "src/a.py",
		line: 12,
		closed: false,
		outdated: false,
		author: "claude[bot]",
		text: "This loses the last row.",
		answered_by: "yelrom0",
		answer: "Fixed in abc1234.",
		url: "https://github.com/yelrom0/udl/pull/3#discussion_r1",
		...extra,
	};
}

/** The fake context, and the inbox it answers with. */
function draw() {
	return fakeCtx(() => ({ inbox: INBOX }) as JsonObject);
}

/** A page's own `refresh`: what the store gives it, which here is the fake's call again. */
function again(fake: ReturnType<typeof draw>): () => Promise<void> {
	return async () => {
		await fake.ctx.call("orch_inbox", {});
	};
}

/** The Done button of the to-do called `key`. */
const doneOf = (key: string): HTMLElement =>
	within(document.getElementById(key) as HTMLElement).getByRole("button", { name: "Done" });

/** What the screen reader's line says now. */
const told = (): (string | null)[] => screen.getAllByRole("status").map((one) => one.textContent);

describe("Ready to merge (29.8)", () => {
	it("says what is ready, numbered, and the auto merge's state", () => {
		const fake = draw();

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3), row(4)] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);

		expect(screen.getByText("Ready now")).toBeTruthy();
		expect(screen.getByText("#3")).toBeTruthy();
		expect(screen.getByText("#4")).toBeTruthy();
		expect(screen.getByText("auto merge: off")).toBeTruthy();
	});

	it("turns auto merge on and off, and says a refusal", async () => {
		const fake = draw();

		const view = (extra: Partial<MergeList>) =>
			render(<Merge ctx={fake.ctx} merge={list(extra)} project="udl" refresh={again(fake)} />);

		// (Off, with a merger stored: the button turns it on, with the project.)
		view({ auto_merge: false, merger: "claude" });
		fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
		await waitFor(() => {
			expect(
				fake.calls.some(
					(one) =>
						one.name === "orch_set_auto_merge" &&
						JSON.stringify(one.request) === JSON.stringify({ project: "udl", on: true }),
				),
			).toBe(true);
		});

		// (On: it turns it off, and the stored merger is kept.)
		view({ auto_merge: true, merger: "claude" });
		fireEvent.click(screen.getByRole("button", { name: "Turn off" }));
		await waitFor(() => {
			expect(
				fake.calls.some(
					(one) =>
						one.name === "orch_set_auto_merge" &&
						JSON.stringify(one.request) === JSON.stringify({ project: "udl", on: false }),
				),
			).toBe(true);
		});
	});

	it("says which guard files a push changed", () => {
		const fake = draw();
		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3, { guard_files: ["Makefile", "pyproject.toml"] })] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		expect(screen.getByText("Changes its own checks: Makefile, pyproject.toml")).toBeTruthy();
	});

	it("offers no switch to turn on without a merger", () => {
		// (Turning it on needs a merger: with none stored the button is disabled, not a trap.)
		const fake = draw();
		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ auto_merge: false, merger: null })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		expect((screen.getByRole("button", { name: "Turn on" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
	});

	it("says what a refused switch was refused with", async () => {
		const refused = fakeCtx((name) => {
			if (name === "orch_set_auto_merge") {
				throw new Error("only a person turns auto merge on or off");
			}
			return { inbox: INBOX } as JsonObject;
		});
		render(
			<Merge
				ctx={refused.ctx}
				merge={list({ auto_merge: false, merger: "claude" })}
				project="udl"
				refresh={again(refused)}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Turn on" }));
		await waitFor(() => {
			const said = screen.getAllByRole("alert").map((one) => one.textContent ?? "");
			expect(said.some((one) => one.includes("only a person"))).toBe(true);
		});
	});

	it("draws the checks, the review, the merger and who merged it", () => {
		const fake = draw();

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({
					ready: [row(3, { merger: "reviewing", checks: "pass", review: "approve" })],
					done: [
						row(2, {
							state: "done",
							merged_by: "claude (auto merge)",
							followed: ["29.4"],
						}),
					],
				})}
				project="udl"
				refresh={again(fake)}
			/>,
		);

		// (Two rows carry the same words: the badge and the row's own line, so all of them.)
		expect(screen.getAllByText("checks: pass").length).toBeGreaterThan(0);
		expect(screen.getAllByText("review: approve").length).toBeGreaterThan(0);
		expect(screen.getByText("reviewing")).toBeTruthy();
		expect(screen.getByText("merged by claude (auto merge)")).toBeTruthy();
		expect(screen.getByText("followed by 29.4")).toBeTruthy();
		// (Q-8: the title is a link, and an icon says it goes to GitHub.)
		expect(
			document.querySelector('a[href="https://github.com/yelrom0/udl/pull/3"] svg'),
		).toBeTruthy();
	});

	it("says whose merger does auto merge when it is on", () => {
		const fake = draw();

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ auto_merge: true, merger: "claude" })}
				project="udl"
				refresh={again(fake)}
			/>,
		);

		expect(screen.getByText("auto merge: claude")).toBeTruthy();
	});

	it("merges the pull it is asked about, with the head it was listed at", async () => {
		const fake = draw();
		fake.yes = true;

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3)] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Merge" }));

		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_merge")).toBe(true);
		});
		const called = fake.calls.find((one) => one.name === "orch_merge");
		expect(called?.request).toEqual({
			project: "udl",
			key: "29.3",
			confirm: "yelrom0/udl#3",
			sha: "0123456789abcdef",
		});
	});

	it("marks the row a refused merge was about", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_merge") {
				throw new Error("29.3 has moved since it was listed");
			}
			return { inbox: INBOX } as JsonObject;
		});

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3), row(4)] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		fireEvent.click(screen.getAllByRole("button", { name: "Merge" })[0] as HTMLElement);

		await waitFor(() => {
			const marked = document.querySelectorAll('[aria-invalid="true"]');
			expect(marked).toHaveLength(1);
			expect(marked[0]?.textContent).toContain("#3");
		});
	});

	it("says what the merge was refused with, rather than losing the reason", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_merge") {
				throw new Error("29.3 has moved since it was listed");
			}
			return { inbox: INBOX } as JsonObject;
		});

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3)] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Merge" }));

		await waitFor(() => {
			expect(screen.queryByRole("alert")?.textContent).toContain("has moved since it was listed");
		});
	});

	it("takes the confirm with it, so the question names the pull", () => {
		const fake = draw();
		fake.yes = true;

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3)] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Merge" }));

		expect(fake.asked[0]).toContain("yelrom0/udl#3");
	});

	it("offers Merge only on the ready rows, and none while one is in flight", async () => {
		// (A merge that does not land until the test lets it: every button says so meanwhile.)
		const fake = fakeCtx(() => ({ inbox: INBOX }) as JsonObject);
		const asked = new Promise<void>(() => {});
		const original = fake.ctx.call;
		fake.ctx = {
			...fake.ctx,
			call: async (name, request) => {
				if (name === "orch_merge") {
					await asked;
				}
				return await original(name, request);
			},
		};

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({
					ready: [row(3), row(4)],
					coming: [row(5, { blockers: ["29.6 not merged yet"] })],
					held: [row(6, { blockers: ["the bot says wait"] })],
					done: [row(2, { state: "merged", merged_by: "claude" })],
				})}
				project="udl"
				refresh={again(fake)}
			/>,
		);

		// (Only the ready rows have a button at all.)
		expect(screen.getAllByRole("button", { name: "Merge" })).toHaveLength(2);
		fireEvent.click(screen.getAllByRole("button", { name: "Merge" })[0] as HTMLElement);

		// (While one is in flight every button is disabled, not only the one clicked.)
		await waitFor(() => {
			const buttons = screen.getAllByRole("button", { name: "Merging…" }) as HTMLButtonElement[];
			expect(buttons).toHaveLength(2);
			for (const button of buttons) {
				expect(button.disabled).toBe(true);
			}
		});
		expect(screen.queryAllByRole("button", { name: "Merge" })).toHaveLength(0);
	});

	it("says the merge is going on, and only one at a time", async () => {
		// (A merge that does not land until the test lets it: the button says so meanwhile.)
		const fake = fakeCtx(() => ({ inbox: INBOX }) as JsonObject);
		const asked = new Promise<void>(() => {});
		const original = fake.ctx.call;
		fake.ctx = {
			...fake.ctx,
			call: async (name, request) => {
				if (name === "orch_merge") {
					await asked;
				}
				return await original(name, request);
			},
		};

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3)] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Merge" }));

		await waitFor(() => {
			expect(screen.getByRole("button", { name: "Merging…" })).toBeTruthy();
		});
	});

	it("does not merge when the person says no", () => {
		const fake = draw();
		fake.yes = false;

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({ ready: [row(3)] })}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Merge" }));

		expect(fake.calls.some((one) => one.name === "orch_merge")).toBe(false);
	});

	it("lists what is coming, held, and merged lately under their own headings", () => {
		const fake = draw();

		render(
			<Merge
				ctx={fake.ctx}
				merge={list({
					coming: [row(5, { blockers: ["29.6 not merged yet"] })],
					held: [row(6, { blockers: ["the bot says wait"] })],
					done: [row(2, { state: "merged" })],
				})}
				project="udl"
				refresh={again(fake)}
			/>,
		);

		expect(screen.getByText("Coming soon")).toBeTruthy();
		expect(screen.getByText("29.6 not merged yet")).toBeTruthy();
		expect(screen.getByText("Held")).toBeTruthy();
		expect(screen.getByText("the bot says wait")).toBeTruthy();
		expect(screen.getByText("Merged lately")).toBeTruthy();
	});
});

describe("To action (29.8)", () => {
	it("groups what only a person can do into now, after and later", () => {
		const fake = draw();

		render(<Actions actions={ACTIONS} ctx={fake.ctx} project="udl" refresh={again(fake)} />);

		expect(screen.getByText("Now")).toBeTruthy();
		expect(screen.getByText("After")).toBeTruthy();
		expect(screen.getByText("Later")).toBeTruthy();
	});

	it("finishes one with its result", async () => {
		const fake = draw();

		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);
		fireEvent.change(screen.getByLabelText("Result for A-1"), {
			target: { value: "Reviewed it by hand" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Done" }));

		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_finish_action")).toBe(true);
		});
		const called = fake.calls.find((one) => one.name === "orch_finish_action");
		expect(called?.request).toEqual({
			project: "udl",
			key: "A-1",
			result: "Reviewed it by hand",
		});
	});

	it("says a finished to-do is done at once, before the list is read again, with Undo (45.45)", async () => {
		const fake = draw();
		let release = (): void => {};
		const held = new Promise<void>((done) => {
			release = done;
		});
		const refresh = vi.fn(async () => {
			await held;
		});
		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={refresh} />);
		fireEvent.change(screen.getByLabelText("Result for A-1"), {
			target: { value: "Done" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Done" }));

		await waitFor(() => {
			expect(screen.queryByLabelText("Result for A-1")).toBeNull();
		});
		expect(document.getElementById("A-1")?.textContent).toContain("Finished");
		expect(screen.getByRole("button", { name: "Undo" })).toBeTruthy();
		expect(told()).toContain("A-1 is done. Undo is available.");
		release();
		await waitFor(() => expect(refresh).toHaveBeenCalled());
	});

	it("keeps the done row in its place when the list no longer has it, until its time is over (45.45)", async () => {
		const fake = draw();
		const three = ["A-1", "A-2", "A-3"].map((key) => ({ ...ACTION, key, title: key }));
		const page = (actions: readonly Action[]) => (
			<Actions actions={actions} ctx={fake.ctx} project="udl" refresh={async () => {}} />
		);
		const view = render(page(three));
		vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
		try {
			fireEvent.change(screen.getByLabelText("Result for A-2"), { target: { value: "Sent" } });
			await act(async () => {
				fireEvent.click(doneOf("A-2"), { detail: 1 });
				await vi.advanceTimersByTimeAsync(0);
			});
			view.rerender(page(three.filter((one) => one.key !== "A-2")));

			const ids = (): string[] =>
				[...document.querySelectorAll("li[id^='A-']")].map((one) => one.id);
			expect(ids()).toEqual(["A-1", "A-2", "A-3"]);

			await act(async () => {
				await vi.advanceTimersByTimeAsync(10_000);
			});
			await act(async () => {
				await vi.advanceTimersByTimeAsync(400);
			});
			expect(ids()).toEqual(["A-1", "A-3"]);
		} finally {
			vi.useRealTimers();
		}
	});

	it("opens it again with the text that was typed (45.45)", async () => {
		const fake = draw();
		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);
		fireEvent.change(screen.getByLabelText("Result for A-1"), { target: { value: "Sent it." } });
		fireEvent.click(screen.getByRole("button", { name: "Done" }));
		fireEvent.click(await screen.findByRole("button", { name: "Undo" }));

		const box = await screen.findByLabelText<HTMLTextAreaElement>("Result for A-1");
		expect(box.value).toBe("Sent it.");
		expect(fake.calls.find((one) => one.name === "orch_undo_action")?.request).toEqual({
			project: "udl",
			key: "A-1",
		});
		expect(told()).toContain("A-1 is open again.");
	});

	it("says what taking it back was refused with, and keeps the row (45.45)", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_undo_action") {
				throw new Error("A-1 isn't done: it is dropped");
			}
			return {} as JsonObject;
		});
		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);
		fireEvent.change(screen.getByLabelText("Result for A-1"), { target: { value: "Sent it." } });
		fireEvent.click(screen.getByRole("button", { name: "Done" }));
		fireEvent.click(await screen.findByRole("button", { name: "Undo" }));

		await waitFor(() => {
			expect(screen.queryByRole("alert")?.textContent).toContain("it is dropped");
		});
		expect(screen.getByRole("button", { name: "Undo" })).toBeTruthy();
	});

	it.each([
		"orch_finish_action",
		"orch_undo_action",
	])("says nothing of %s in another project that was opened meanwhile (45.45)", async (slow) => {
		let answer = (): void => {};
		const fake = fakeCtx(async (name) => {
			if (name === slow) {
				await new Promise<void>((done) => {
					answer = done;
				});
			}
			return {} as JsonObject;
		});
		const page = (project: string, actions: readonly Action[]) => (
			<Actions actions={actions} ctx={fake.ctx} project={project} refresh={async () => {}} />
		);
		const other = { ...ACTION, key: "A-7", title: "Something else" };
		const view = render(page("udl", [ACTION]));
		fireEvent.change(screen.getByLabelText("Result for A-1"), { target: { value: "Sent." } });
		fireEvent.click(doneOf("A-1"), { detail: 1 });
		if (slow === "orch_undo_action") {
			fireEvent.click(await screen.findByRole("button", { name: "Undo" }), { detail: 1 });
		}

		view.rerender(page("media", [other]));
		await act(async () => {
			answer();
		});

		expect(document.getElementById("A-1")).toBeNull();
		expect(document.getElementById("A-7")).toBeTruthy();
		expect(told().join("")).toBe("");
	});

	it.each([
		"orch_finish_action",
		"orch_undo_action",
	])("keeps a late refusal of %s out of another project (45.45)", async (slow) => {
		let refuse = (): void => {};
		const fake = fakeCtx(async (name) => {
			if (name === slow) {
				await new Promise<void>((_, no) => {
					refuse = () => no(new Error("not yours"));
				});
			}
			return {} as JsonObject;
		});
		const page = (project: string) => (
			<Actions actions={[ACTION]} ctx={fake.ctx} project={project} refresh={async () => {}} />
		);
		const view = render(page("udl"));
		fireEvent.change(screen.getByLabelText("Result for A-1"), { target: { value: "Sent." } });
		fireEvent.click(doneOf("A-1"), { detail: 1 });
		if (slow === "orch_undo_action") {
			fireEvent.click(await screen.findByRole("button", { name: "Undo" }), { detail: 1 });
		}

		view.rerender(page("media"));
		await act(async () => {
			refuse();
		});

		expect(screen.queryByRole("alert")).toBeNull();
	});

	it("leaves another project without the last one's refusal (45.45)", async () => {
		const fake = fakeCtx(() => {
			throw new Error("only a person finishes this");
		});
		const page = (project: string) => (
			<Actions actions={[ACTION]} ctx={fake.ctx} project={project} refresh={async () => {}} />
		);
		const view = render(page("udl"));
		fireEvent.change(screen.getByLabelText("Result for A-1"), { target: { value: "Sent." } });
		fireEvent.click(doneOf("A-1"), { detail: 1 });
		await screen.findByRole("alert");

		view.rerender(page("media"));

		expect(screen.queryByRole("alert")).toBeNull();
	});

	it("finishes two at once, each with its own button (45.45)", async () => {
		const release = new Map<string, () => void>();
		const fake = fakeCtx(
			(name, request) =>
				new Promise<JsonObject>((done) => {
					expect(name).toBe("orch_finish_action");
					release.set(String(request.key), () => done({}));
				}),
		);
		const two = [ACTION, { ...ACTION, key: "A-2", title: "Another" }];
		render(<Actions actions={two} ctx={fake.ctx} project="udl" refresh={async () => {}} />);
		for (const key of ["A-1", "A-2"]) {
			fireEvent.change(screen.getByLabelText(`Result for ${key}`), { target: { value: "x" } });
			fireEvent.click(doneOf(key), { detail: 1 });
		}
		expect(screen.getAllByRole("button", { name: "Finishing…" })).toHaveLength(2);

		await act(async () => {
			release.get("A-1")?.();
		});

		expect(await screen.findByRole("button", { name: "Undo" })).toBeTruthy();
		expect(screen.getAllByRole("button", { name: "Finishing…" })).toHaveLength(1);
	});

	it("asks for what came of it when the result box is empty, and puts the cursor there (45.68)", async () => {
		const fake = draw();
		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);
		const box = screen.getByLabelText("Result for A-1");

		fireEvent.click(screen.getByRole("button", { name: "Done" }));

		const asked = screen.getByText("Write what came of it first.");
		expect(document.activeElement).toBe(box);
		expect(box.getAttribute("aria-invalid")).toBe("true");
		expect(box.getAttribute("aria-describedby")).toBe(asked.id);
		expect(fake.calls.filter((one) => one.name === "orch_finish_action")).toEqual([]);

		fireEvent.change(box, { target: { value: "Reviewed it" } });
		expect(screen.queryByText("Write what came of it first.")).toBeNull();
		expect(box.hasAttribute("aria-describedby")).toBe(false);
		fireEvent.click(screen.getByRole("button", { name: "Done" }));
		await screen.findByRole("button", { name: "Undo" });
	});

	it("takes a finished to-do away at once with Done on its card (45.68)", async () => {
		const fake = draw();
		const view = render(
			<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />,
		);
		fireEvent.change(screen.getByLabelText("Result for A-1"), { target: { value: "It is in" } });
		fireEvent.click(screen.getByRole("button", { name: "Done" }));
		await screen.findByRole("button", { name: "Undo" });
		view.rerender(<Actions actions={[]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);
		expect(document.getElementById("A-1")?.textContent).toContain("Finished");

		fireEvent.click(screen.getByRole("button", { name: "Done" }), { detail: 1 });

		await waitFor(() => expect(document.getElementById("A-1")).toBeNull());
		expect(screen.getByText("Nothing needs a person.")).toBeTruthy();
		expect(fake.calls.filter((one) => one.name === "orch_finish_action")).toHaveLength(1);
	});

	it("says what finishing one was refused with", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_finish_action") {
				throw new Error("A-1 is not a person's to finish");
			}
			return {} as JsonObject;
		});

		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);
		fireEvent.change(screen.getByLabelText("Result for A-1"), {
			target: { value: "Reviewed it by hand" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Done" }));

		await waitFor(() => {
			expect(screen.queryByRole("alert")?.textContent).toContain("not a person's to finish");
		});
	});

	it("draws a to-do's text as markdown, keeping a script or a handler as text", () => {
		const fake = draw();
		const text = [
			"- one",
			"- two",
			"",
			"[the spec](https://example.com/spec)",
			"",
			"```",
			"udl --help",
			"```",
			"",
			"<script>alert(1)</script><img src=x onerror=alert(2)>",
		].join("\n");
		render(
			<Actions
				actions={[{ ...ACTION, text }]}
				ctx={fake.ctx}
				project="udl"
				refresh={again(fake)}
			/>,
		);

		expect(screen.getAllByRole("listitem").length).toBeGreaterThanOrEqual(3);
		expect(screen.getByRole("link", { name: "the spec" }).getAttribute("href")).toBe(
			"https://example.com/spec",
		);
		expect(screen.getByText("udl --help").tagName).toBe("CODE");
		expect(document.querySelector("script")).toBeNull();
		expect(document.querySelector("img")?.getAttribute("onerror")).toBeNull();
	});

	it("gives each to-do an id of its key and shows the key", () => {
		const fake = draw();
		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);

		expect(document.getElementById("A-1")?.textContent).toContain("Look at the pull");
		expect(screen.getByText("A-1")).toBeTruthy();
	});

	it("says beside a to-do how many others its task still has, and nothing at zero", () => {
		const fake = draw();
		const { rerender } = render(
			<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />,
		);
		expect(screen.queryByText(/more for/)).toBeNull();

		rerender(
			<Actions
				actions={[ACTION, { ...ACTION, key: "A-2", title: "Another thing" }]}
				ctx={fake.ctx}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		expect(screen.getAllByText("1 more for 29.3")).toHaveLength(2);
	});

	it("says which task a to-do waits for, as a link (45.42)", () => {
		const fake = draw();
		render(
			<Actions
				actions={[{ ...ACTION, task: null, when: "after", after: "25.3" }]}
				ctx={fake.ctx}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		const link = screen.getByRole("link", { name: "25.3" });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/25.3");
		expect(link.parentElement?.textContent).toBe("after 25.3");
	});

	it("links the ask to choose another model to its agent (45.42)", () => {
		const fake = draw();
		render(
			<Actions
				actions={[
					{
						...ACTION,
						key: "model-deepseek-a-one",
						title: "Choose another model for deepseek-a",
						task: null,
						agent: "deepseek-a",
					},
				]}
				ctx={fake.ctx}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		const link = screen.getByRole("link", { name: "Choose another model for deepseek-a" });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/agents/deepseek-a");
	});
});

describe("To action, mine or everybody's (45.42)", () => {
	it("starts with mine, and All asks for everybody's", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "udl" }] };
			}
			if (name === "orch_inbox") {
				return { ...pageInbox([ACTION]), who: request.who ?? "me" };
			}
			return {};
		});
		render(<ActionsPageView ctx={fake.ctx} path="actions" params={{}} search={{}} />);
		const mine = await screen.findByRole("button", { name: "Mine" });
		expect(mine.getAttribute("aria-pressed")).toBe("true");

		fireEvent.click(screen.getByRole("button", { name: "All" }));
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "All" }).getAttribute("aria-pressed")).toBe("true");
		});
		const asked = fake.calls.filter((one) => one.name === "orch_inbox").map((one) => one.request);
		expect(asked).toEqual([
			{ project: "udl", pulls: false },
			{ who: "all", project: "udl", pulls: false },
		]);
	});
});

/** The inbox page's answer, with `actions`. */
function pageInbox(actions: JsonObject[]): JsonObject {
	return {
		project: "udl",
		who: "me",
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
		questions: [],
		actions,
		agents: [],
		updated_at: "2026-12-26T10:00:00Z",
	};
}

/** Record which element `scrollIntoView` was called on, by its id. */
function scrolls(): string[] {
	const scrolled: string[] = [];
	Object.defineProperty(Element.prototype, "scrollIntoView", {
		configurable: true,
		writable: true,
		value: function (this: Element) {
			scrolled.push(this.id);
		},
	});
	return scrolled;
}

describe("who a to-do is for (45.55)", () => {
	it("says it in each row, and that whoever it was for isn't here any more", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "udl" }] };
			}
			if (name === "orch_inbox") {
				return pageInbox([
					{ ...ACTION, assignee: "user:kim", for_me: true },
					{ ...ACTION, key: "A-2", assignee: "group:floor", for_me: true },
					{ ...ACTION, key: "A-3", assignee: null, for_me: true },
					{ ...ACTION, key: "A-4", assignee: "role:cook", for_me: true, returned: true },
				]);
			}
			return {};
		});
		render(<ActionsPageView ctx={fake.ctx} path="actions" params={{}} search={{}} />);
		await screen.findAllByText("Look at the pull");

		const row = (key: string) => within(document.getElementById(key) as HTMLElement);
		expect(row("A-1").getByText("for you")).toBeTruthy();
		expect(row("A-2").getByText("for group floor")).toBeTruthy();
		expect(row("A-3").getByText("for anyone")).toBeTruthy();
		expect(row("A-4").getByText("for anyone: role cook isn't here any more")).toBeTruthy();
	});
});

describe("To action, coming in at a to-do (#A-1) (45.20)", () => {
	it("scrolls to it when the answer is already there", async () => {
		const scrolled = scrolls();
		window.history.replaceState({}, "", "/ui/p/orch/actions#A-1");
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "udl" }] };
			}
			if (name === "orch_inbox") {
				return pageInbox([ACTION]);
			}
			return {};
		});
		render(<ActionsPageView ctx={fake.ctx} path="actions" params={{}} search={{}} />);

		await screen.findByText("Look at the pull");
		await waitFor(() => {
			expect(scrolled).toContain("A-1");
		});
	});

	it("scrolls to it when the answer arrives later", async () => {
		const scrolled = scrolls();
		window.history.replaceState({}, "", "/ui/p/orch/actions#A-1");
		let release = (_value: JsonObject) => {};
		const answer = new Promise<JsonObject>((resolve) => {
			release = resolve;
		});
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "udl" }] };
			}
			if (name === "orch_inbox") {
				return answer;
			}
			return {};
		});
		render(<ActionsPageView ctx={fake.ctx} path="actions" params={{}} search={{}} />);

		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_inbox")).toBe(true);
		});
		expect(scrolled).toEqual([]);
		release(pageInbox([ACTION]));
		await screen.findByText("Look at the pull");
		await waitFor(() => {
			expect(scrolled).toContain("A-1");
		});
	});

	it("scrolls once per address, not at every refresh, and again when the address changes", async () => {
		const scrolled = scrolls();
		window.history.replaceState({}, "", "/ui/p/orch/actions#A-1");
		const fake = draw();
		const { rerender } = render(
			<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />,
		);
		await waitFor(() => {
			expect(scrolled).toEqual(["A-1"]);
		});
		// (The list is read again: a new row appears, and the page stays where it is.)
		rerender(
			<Actions
				actions={[ACTION, { ...ACTION, key: "A-2", title: "Another one" }]}
				ctx={fake.ctx}
				project="udl"
				refresh={again(fake)}
			/>,
		);
		expect(scrolled).toEqual(["A-1"]);
		// (The address changes while the page is open: it follows the new one.)
		window.history.replaceState({}, "", "/ui/p/orch/actions#A-2");
		window.dispatchEvent(new Event("hashchange"));
		await waitFor(() => {
			expect(scrolled).toEqual(["A-1", "A-2"]);
		});
	});

	it("draws the page when the address is broken (#%)", () => {
		scrolls();
		window.history.replaceState({}, "", "/ui/p/orch/actions#%");
		const fake = draw();
		render(<Actions actions={[ACTION]} ctx={fake.ctx} project="udl" refresh={again(fake)} />);

		expect(screen.getByText("Look at the pull")).toBeTruthy();
	});
});

/** The inbox the page reads, as `orch_inbox` sends it. */
const INBOX = {
	project: "udl",
	merge: {
		project: "udl",
		auto_merge: false,
		merger: null,
		ready: [],
		coming: [],
		held: [],
		done: [],
	},
	questions: [],
	actions: [],
	agents: [],
	updated_at: "2026-11-21T10:00:00Z",
};

/** One thing only a person can do. */
const ACTION = {
	key: "A-1",
	title: "Look at the pull",
	text: "It needs a person",
	when: "now",
	after: null,
	task: "29.3",
	agent: null,
	assignee: "",
	for_me: true,
	returned: false,
	notes: [],
};

/** Three of them, one per group. */
const ACTIONS = [
	ACTION,
	{ ...ACTION, key: "A-2", title: "When the base merges", when: "after", after: "29.2" },
	{ ...ACTION, key: "A-3", title: "Later on", when: "later", after: null },
];

describe("the open review threads of a pull (45.61)", () => {
	/** The page with one pull waiting, and what it was asked to call. */
	function waiting(threads: readonly PullThread[], answer: () => JsonObject = () => ({})) {
		const fake = fakeCtx((name) => (name === "orch_close_thread" ? answer() : {}));
		const refresh = vi.fn(async () => {});
		const view = (left: readonly PullThread[]) => (
			<Merge
				ctx={fake.ctx}
				// (The inbox's list doesn't say its project, so its rows don't either.)
				merge={list({ project: "", coming: [row(3, { project: "", threads: left })] })}
				project="udl"
				refresh={refresh}
			/>
		);
		const drawn = render(view(threads));
		const closed = () =>
			fake.calls.filter((one) => one.name === "orch_close_thread").map((one) => one.request);
		return { closed, refresh, redraw: (left: readonly PullThread[]) => drawn.rerender(view(left)) };
	}

	it("reads them from the merge list", () => {
		const read = mergeListOf({
			project: "udl",
			coming: [{ task: "29.3", threads: [{ ...thread(), line: null }] }, { task: "29.4" }],
		});

		expect(read.coming[0]?.threads).toEqual([thread({ line: null })]);
		expect(read.coming[1]?.threads).toEqual([]);
	});

	it("says where each is, who said what, and what was answered", () => {
		waiting([thread()]);

		const threads = screen.getByRole("list", { name: "Open review threads of #3" });
		expect(threads.textContent).toContain("claude[bot]");
		expect(threads.textContent).toContain("This loses the last row.");
		expect(threads.textContent).toContain("yelrom0");
		expect(threads.textContent).toContain("Fixed in abc1234.");
		expect(screen.getByRole("link", { name: "src/a.py:12" }).getAttribute("href")).toBe(
			"https://github.com/yelrom0/udl/pull/3#discussion_r1",
		);
		// (An answered one needs no more words: there is no box to fill.)
		expect(screen.queryByRole("textbox")).toBeNull();
	});

	it("names the file alone for a thread on a whole file, and says its lines changed", () => {
		waiting([thread({ line: null, outdated: true })]);

		expect(screen.getByRole("link", { name: "src/a.py" })).toBeTruthy();
		expect(screen.getByText("its lines changed since")).toBeTruthy();
	});

	it("closes an answered one, and reads the list again", async () => {
		const { closed, refresh, redraw } = waiting([thread()]);

		fireEvent.click(screen.getByRole("button", { name: "Close the thread at src/a.py:12" }));

		await waitFor(() => {
			expect(refresh).toHaveBeenCalledTimes(1);
		});
		expect(closed()).toEqual([{ project: "udl", key: "29.3", thread: "PRRT_1" }]);
		redraw([]);
		expect(screen.queryByRole("list", { name: "Open review threads of #3" })).toBeNull();
	});

	it("asks for an answer first where nobody gave one", async () => {
		const { closed } = waiting([thread({ answered_by: "", answer: "" })]);
		const close = () =>
			screen.getByRole("button", { name: "Close the thread at src/a.py:12" }) as HTMLButtonElement;

		expect(close().disabled).toBe(true);
		const box = screen.getByRole("textbox", { name: "What became of the thread at src/a.py:12" });
		fireEvent.change(box, { target: { value: "   " } });
		expect(close().disabled).toBe(true);
		fireEvent.change(box, { target: { value: " It is meant to. " } });
		fireEvent.click(close());

		await waitFor(() => {
			expect(closed()).toEqual([
				{ project: "udl", key: "29.3", thread: "PRRT_1", reply: "It is meant to." },
			]);
		});
	});

	it("says why one could not be closed, keeps its answer, and can be tried again", async () => {
		const { closed, refresh } = waiting([thread({ answered_by: "", answer: "" })], () => {
			throw new Error("GitHub would not let udl close it");
		});
		const box = screen.getByRole("textbox", {
			name: "What became of the thread at src/a.py:12",
		}) as HTMLTextAreaElement;
		fireEvent.change(box, { target: { value: "It is meant to." } });

		fireEvent.click(screen.getByRole("button", { name: "Close the thread at src/a.py:12" }));

		expect((await screen.findByRole("alert")).textContent).toBe(
			"GitHub would not let udl close it",
		);
		expect(refresh).not.toHaveBeenCalled();
		expect(box.value).toBe("It is meant to.");
		fireEvent.click(screen.getByRole("button", { name: "Close the thread at src/a.py:12" }));
		await waitFor(() => {
			expect(closed()).toHaveLength(2);
		});
	});

	it("draws none for a pull without one", () => {
		waiting([]);

		expect(screen.queryByRole("list", { name: /^Open review threads/ })).toBeNull();
	});
});
