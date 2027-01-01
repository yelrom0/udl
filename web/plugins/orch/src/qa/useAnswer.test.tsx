/**
 * ----------------------
 * - useAnswer.test.tsx -
 * ----------------------
 *
 * Answering and taking back while the page moves on to another project (45.45): what comes back
 * late belongs to the project that was left, so the new one shows nothing of it.
 */

import { act, renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { questionOf } from "../model";
import { fakeCtx, settle } from "../testing/fake";
import { useAnswer } from "./useAnswer";

const QUESTION = questionOf({ key: "Q-8", project: "udl", title: "Which one?", options: ["One"] });

/** The hook in project `udl`, with one call of udl's that answers only when it is let. */
function held(name: string) {
	let end: { ok: () => void; no: (why: Error) => void } = { ok: () => {}, no: () => {} };
	const fake = fakeCtx(async (called) => {
		if (called === name) {
			await new Promise<void>((ok, no) => {
				end = { ok, no };
			});
		}
		return {};
	});
	const hook = renderHook(({ project }) => useAnswer(fake.ctx, project, async () => {}), {
		initialProps: { project: "udl" },
	});
	return { ...hook, ok: () => end.ok(), no: (why: string) => end.no(new Error(why)) };
}

describe("an answer that comes back in another project (45.45)", () => {
	it.each(["ok", "no"] as const)("shows nothing of an answer there (%s)", async (how) => {
		const { result, rerender, ...call } = held("orch_answer");
		act(() => result.current.answer(QUESTION, "One"));
		expect(result.current.answering.has("Q-8")).toBe(true);

		rerender({ project: "media" });
		await act(async () => {
			call[how]("not yours");
			await settle();
		});

		expect(result.current.settled.size).toBe(0);
		expect(result.current.answering.size).toBe(0);
		expect(result.current.told).toBe("");
		expect(result.current.refused).toBeNull();
	});

	it.each(["ok", "no"] as const)("shows nothing of an Undo there (%s)", async (how) => {
		const { result, rerender, ...call } = held("orch_undo_answer");
		await act(async () => {
			result.current.answer(QUESTION, "One");
			await settle();
		});
		act(() => result.current.undo(QUESTION));
		expect(result.current.undoing.has("Q-8")).toBe(true);

		rerender({ project: "media" });
		await act(async () => {
			call[how]("not yours");
			await settle();
		});

		expect(result.current.settled.size).toBe(0);
		expect(result.current.undoing.size).toBe(0);
		expect(result.current.told).toBe("");
		expect(result.current.refused).toBeNull();
	});
});
