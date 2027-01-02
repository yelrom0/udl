import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { pageCrumbs } from "../crumbs";
import { Elsewhere } from "../elsewhere";
import { usePageProject, useQuestions, useWho } from "../hooks";
import { type Question, waitsForMe } from "../model";
import { Page, Said } from "../page";
import { inPlace, keysAbove, SettledSaid } from "../settled";
import { WhoSwitch } from "../whoSwitch";
import { Answered, OfOthers, OpenQuestions } from "./questions";
import { useAnswer } from "./useAnswer";

/** What the Q&A page is for, in a line (29.1's screen). */
const WHAT = "What agents are asking, and what was decided: the blocking ones first.";

/** A question's key, as the settled rows go by it. */
const keyOf = (one: Question): string => one.key;

/**
 * The questions (29.7): what its reader is asked, the blocking ones pinned on top, the rest in
 * one card, and what has been answered under them. Under All (45.55) also what others are asked,
 * as far as the reader may see it: what they asked themselves, and for an owner or admin of the
 * workspace everything. One list has both, so choosing reads nothing.
 *
 * It reads the same questions as the inbox (29.3), through a store that watches 28.5's
 * `orch.question.asked` and `orch.question.answered`, so a question asked while the page is open
 * arrives without a reload. Answering is 29.3's handler, shared: `orch_answer`, then a read.
 */
export const QaPage: Component<RouteProps> = ({ ctx, search }) => {
	const page = usePageProject(ctx, "questions", search, true);
	const ready = page.loaded && page.error === null && !page.none;
	const [who = "me", setWho] = useWho(page.project);
	const {
		project,
		questions: readQuestions,
		error,
		refresh,
	} = useQuestions(ctx, page.project, ready);
	const questions = page.none ? [] : readQuestions;
	// (29.3's handler, shared with the inbox: one place decides what answering does. The project
	// is the page's, else the store's own, from `orch_list_questions`' answer.)
	const { answering, refused, settled, undoing, told, answer, undo, gone } = useAnswer(
		ctx,
		page.project !== "" ? page.project : project,
		refresh,
	);
	const shownError = page.none ? null : (page.error ?? error);

	if (shownError !== null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Q&A")} title="Q&A">
				<p className="text-error" role="alert">
					{shownError}
				</p>
			</Page>
		);
	}
	if (questions === null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Q&A")} title="Q&A">
				<Said>{WHAT}</Said>
				<Said>Reading what is being asked…</Said>
			</Page>
		);
	}

	const open = questions.filter((one) => waitsForMe(one) && !settled.has(one.key));
	// (What was answered a moment ago stands where it stood, and not yet among the answered.)
	const shown = inPlace(questions.filter(waitsForMe), settled, keyOf);
	const others = questions.filter((one) => one.state === "open" && !one.for_me);
	// (udl's list may still call it open: it was answered here.)
	const done = questions.filter(
		(one) => (one.state !== "open" || settled.has(one.key)) && (who === "all" || one.for_me),
	);

	return (
		<Page ctx={ctx} crumbs={pageCrumbs("Q&A")} title="Q&A">
			<Said>{WHAT}</Said>
			<WhoSwitch onChoose={setWho} shown={who} />
			<Elsewhere kinds={["question"]} page="questions" project={page.project} />
			<div className="flex flex-wrap items-baseline gap-2">
				<h2 className="text-lg font-semibold">{`${open.length} open`}</h2>
				<span className="text-sm opacity-70">
					{`· ${open.filter((one) => one.blocking).length} blocking · ${done.length} answered`}
				</span>
			</div>
			{refused !== null && (
				<p className="alert alert-error alert-soft text-sm" role="alert">
					{refused}
				</p>
			)}
			<SettledSaid text={told} />
			<OpenQuestions
				answer={(question, choice, byKeyboard) => {
					answer(question, choice, { above: keysAbove(shown, question.key, keyOf), byKeyboard });
				}}
				answering={answering}
				gone={gone}
				questions={shown}
				settled={settled}
				undo={undo}
				undoing={undoing}
			/>
			{who === "all" && <OfOthers questions={others} />}
			<Answered
				justNow={done.filter((one) => settled.has(one.key)).length}
				questions={done.filter((one) => !settled.has(one.key))}
			/>
		</Page>
	);
};
