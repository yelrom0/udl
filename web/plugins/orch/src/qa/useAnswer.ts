import type { UIContext } from "@udl/ui-sdk";
import { useEffect, useRef, useState } from "react";
import { messageOf } from "../json";
import { withKey, withoutKey } from "../keys";
import type { Question } from "../model";
import { type Settled, useSettled } from "../settled";
import { hideWaiting, refreshWaitingNow, showWaiting } from "../waiting";

/** How a question was answered, as far as its row needs it afterwards (45.45). */
export interface AnsweredHow {
	/** The keys above it, the nearest first. */
	readonly above?: readonly string[];
	readonly byKeyboard?: boolean;
}

/** What a page that answers questions is given: what is in flight, why one was refused, and the
 * answer itself (29.3, 29.7 — the same handler, so a question behaves the same on both). */
export interface Answering {
	/** The questions being answered, one per answer in flight: their buttons say so and take no
	 * click. */
	readonly answering: ReadonlySet<string>;
	/** A refusal, as udl said it (the question stays, and so does the reason). */
	readonly refused: string | null;
	/** What was answered on this page a moment ago, by key (45.45). */
	readonly settled: ReadonlyMap<string, Settled<Question>>;
	/** The questions whose answer is being taken back. */
	readonly undoing: ReadonlySet<string>;
	/** What a screen reader is told of the last answer or undo. */
	readonly told: string;
	/** Answer `question` with `choice`: `orch_answer`, then a read so the page shows it at once
	 * (rather than when `orch.question.answered` arrives). */
	answer(question: Question, choice: string, how?: AnsweredHow): void;
	/** Take its answer back: `orch_undo_answer`, then a read. */
	undo(question: Question): void;
	/** Its time as a settled row is over. */
	gone(key: string): void;
}

/**
 * Answering a question (29.3's handler, shared with 29.7): each question's own answer, so one
 * landing does not take the "Answering…" off another that is still out — two different questions
 * may be answered at once. An answer stays on the page with Undo for a while (45.45).
 */
export function useAnswer(
	ctx: UIContext,
	project: string,
	refresh: () => Promise<void>,
): Answering {
	const [answering, setAnswering] = useState<ReadonlySet<string>>(() => new Set());
	const [undoing, setUndoing] = useState<ReadonlySet<string>>(() => new Set());
	const [refused, setRefused] = useState<string | null>(null);
	const [told, setTold] = useState("");
	const settling = useSettled<Question>(project);
	const liveProject = useRef(project);
	liveProject.current = project;
	useEffect(() => {
		void project;
		setAnswering(new Set());
		setUndoing(new Set());
		setRefused(null);
		setTold("");
	}, [project]);

	const answer = (question: Question, choice: string, how: AnsweredHow = {}): void => {
		const asked = project;
		setAnswering((was) => withKey(was, question.key));
		setRefused(null);
		hideWaiting("question", question.key, project);
		void (async () => {
			try {
				await ctx.call("orch_answer", { project, key: question.key, answer: choice });
				if (liveProject.current === asked) {
					settling.add(question.key, {
						item: question,
						said: `Answered: ${choice}`,
						above: how.above ?? [],
						byKeyboard: how.byKeyboard ?? false,
					});
					setTold(`${question.key} is answered. Undo is available.`);
				}
			} catch (failure) {
				showWaiting("question", question.key, project);
				// (A refusal is udl's, and it says why: the question stays, and the reason does too.)
				if (liveProject.current === asked) {
					setRefused(messageOf(failure));
				}
			}
			// (The read comes before the button is taken back: a second click while it is out would
			// answer a question that is already answered. `orch.question.answered` would read it
			// too, but the button would wait for the event to arrive.)
			await refresh();
			if (liveProject.current === asked) {
				setAnswering((was) => withoutKey(was, question.key));
			}
		})();
	};

	const undo = (question: Question): void => {
		const asked = project;
		setUndoing((was) => withKey(was, question.key));
		setRefused(null);
		void (async () => {
			let opened = false;
			try {
				await ctx.call("orch_undo_answer", { project, key: question.key });
				opened = true;
				showWaiting("question", question.key, project);
				refreshWaitingNow();
			} catch (failure) {
				if (liveProject.current === asked) {
					setRefused(messageOf(failure));
				}
			}
			// (Read before the row goes back: until then the list still has it answered, and the
			// question would be gone for a moment.)
			await refresh();
			if (liveProject.current === asked) {
				setUndoing((was) => withoutKey(was, question.key));
				if (opened) {
					settling.drop(question.key);
					setTold(`${question.key} is open again.`);
				}
			}
		})();
	};

	return {
		answering,
		refused,
		settled: settling.rows,
		undoing,
		told,
		answer,
		undo,
		gone: settling.drop,
	};
}
