import type { JsonObject } from "@udl/ui-sdk";
import { describe, expect, it } from "vitest";
import type { StoreApi } from "zustand/vanilla";
import type { Question } from "../model";
import { fakeCtx, settle } from "../testing/fake";
import { type QuestionsState, questionsStore } from "./questions";

/** A question as `orch_list_questions` sends one (28.1). */
function question(key: string, over: JsonObject = {}): JsonObject {
	return {
		key,
		project: "udl",
		title: `Question ${key}`,
		text: "",
		asked_by: "deepseek-b",
		to: "humans",
		for_me: true,
		state: "open",
		task: "27.3",
		options: [],
		blocking: false,
		answer: null,
		answered_by: null,
		outcome: null,
		escalated: false,
		...over,
	};
}

describe("the questions store (29.7)", () => {
	it("reads every question once when it is made, in every state", async () => {
		const fake = fakeCtx(() => ({ project: "udl", questions: [question("Q-1")] }));

		const { store, stop } = questionsStore(fake.ctx);
		await settle();

		expect(questions(store).map((one) => one.key)).toEqual(["Q-1"]);
		expect(store.getState().error).toBeNull();
		// (Every state: the answered ones are the point of the page, and the operation's default
		// is the open ones alone.)
		expect(fake.calls[0]?.request).toEqual({ state: null });
		expect(store.getState().project).toBe("udl");
		// (And the drawer's question count (29.7's follow-up): what is still open.)
		expect(fake.navCounts).toContainEqual({ route: "questions", count: 1 });
		stop();
	});

	it("counts in the menu what its reader is asked, as the bell does, not what others are", async () => {
		const fake = fakeCtx(() => ({
			project: "udl",
			questions: [
				question("Q-1"),
				question("Q-13", { to: "claude", for_me: false, blocking: true }),
			],
		}));

		const { store, stop } = questionsStore(fake.ctx);
		await settle();

		expect(questions(store)).toHaveLength(2);
		expect(fake.navCounts.at(-1)).toEqual({ route: "questions", count: 1 });
		stop();
	});

	it("reads again when a question is asked or answered (28.5's events)", async () => {
		let asked = 0;
		const fake = fakeCtx(() => {
			asked += 1;
			return { project: "udl", questions: [question(`Q-${asked}`)] };
		});

		const { store, stop } = questionsStore(fake.ctx);
		await settle();
		expect(questions(store).map((one) => one.key)).toEqual(["Q-1"]);

		await actEmit(fake, "orch_question");
		expect(questions(store).map((one) => one.key)).toEqual(["Q-2"]);

		await actEmit(fake, "orch_question");
		expect(questions(store).map((one) => one.key)).toEqual(["Q-3"]);

		// (And nothing else moves it: another kind is not a question's.)
		await actEmit(fake, "orch_task");
		expect(questions(store).map((one) => one.key)).toEqual(["Q-3"]);
		stop();
	});

	it("reads again once when the live connection comes back after a break", async () => {
		const fake = fakeCtx(() => ({ project: "udl", questions: [question("Q-1")] }));
		const { stop } = questionsStore(fake.ctx);
		await settle();

		fake.setConnection("connecting");
		fake.setConnection("live");
		await settle();
		await settle();

		expect(fake.calls.map((one) => one.name)).toEqual([
			"orch_list_questions",
			"orch_list_questions",
		]);
		stop();
	});

	it("says what reading them failed with", async () => {
		const fake = fakeCtx(() => {
			throw new Error("the database is closed");
		});

		const { store, stop } = questionsStore(fake.ctx);
		await settle();

		expect(store.getState().questions).toBeNull();
		expect(store.getState().project).toBe("");
		expect(store.getState().error).toContain("the database is closed");
		stop();
	});

	it("reads nothing after it is stopped", async () => {
		const fake = fakeCtx(() => ({ project: "udl", questions: [question("Q-1")] }));

		const { store, stop } = questionsStore(fake.ctx);
		await settle();
		const before = store.getState().questions;
		const reads = fake.calls.filter((one) => one.name === "orch_list_questions").length;
		stop();

		await actEmit(fake, "orch_question");
		expect(store.getState().questions).toBe(before);
		expect(fake.calls.filter((one) => one.name === "orch_list_questions")).toHaveLength(reads);
	});

	it("reads again only for its own project, workspace and wildcards", async () => {
		const fake = fakeCtx(() => ({ project: "udl", questions: [question("Q-1")] }));
		const { stop } = questionsStore(fake.ctx);
		await settle();
		const count = (): number =>
			fake.calls.filter((one) => one.name === "orch_list_questions").length;
		const before = count();

		fake.emitChange("orch_question", "feature:other/1");
		await settle();
		expect(count()).toBe(before);
		fake.emitChange("orch_question", "feature:udl/29", "other");
		await settle();
		expect(count()).toBe(before);
		fake.emitChange("orch_question", "feature:udl/29");
		await settle();
		expect(count()).toBe(before + 1);
		fake.emitChange("orch_question", "feature:udl/29", "*");
		await settle();
		expect(count()).toBe(before + 2);
		fake.emitChange("*", "workspace", "*");
		await settle();
		expect(count()).toBe(before + 3);
		stop();
	});
});

/** The questions as the store holds them (null until the first read lands). */
function questions(store: StoreApi<QuestionsState>): readonly Question[] {
	const found = store.getState().questions;
	expect(found, "the questions have been read").not.toBeNull();
	return found ?? [];
}

/** Publish an event and let the read it starts settle. */
async function actEmit(fake: ReturnType<typeof fakeCtx>, kind: string): Promise<void> {
	fake.emitChange(kind, "project:udl");
	await settle();
	await settle();
}
