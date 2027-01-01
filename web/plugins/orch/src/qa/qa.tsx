import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { pageCrumbs } from "../crumbs";
import { Elsewhere } from "../elsewhere";
import { usePageProject, useQuestions } from "../hooks";
import { waitsForPeople } from "../model";
import { Page, Said } from "../page";
import { Answered, BetweenAgents, OpenQuestions } from "./questions";
import { useAnswer } from "./useAnswer";

/** What the Q&A page is for, in a line (29.1's screen). */
const WHAT = "What agents are asking, and what was decided: the blocking ones first.";

/**
 * The questions (29.7): every question an agent asked, the blocking ones pinned on top, the rest
 * in one card, what agents ask each other apart, and what has been answered under them.
 *
 * It reads the same questions as the inbox (29.3), through a store that watches 28.5's
 * `orch.question.asked` and `orch.question.answered`, so a question asked while the page is open
 * arrives without a reload. Answering is 29.3's handler, shared: `orch_answer`, then a read.
 */
export const QaPage: Component<RouteProps> = ({ ctx, search }) => {
	const page = usePageProject(ctx, "questions", search, true);
	const ready = page.loaded && page.error === null && !page.none;
	const {
		project,
		questions: readQuestions,
		error,
		refresh,
	} = useQuestions(ctx, page.project, ready);
	const questions = page.none ? [] : readQuestions;
	// (29.3's handler, shared with the inbox: one place decides what answering does. The project
	// is the page's, else the store's own, from `orch_list_questions`' answer.)
	const { answering, refused, answer } = useAnswer(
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

	const open = questions.filter(waitsForPeople);
	const agents = questions.filter((one) => one.state === "open" && !waitsForPeople(one));
	const done = questions.filter((one) => one.state !== "open");

	return (
		<Page ctx={ctx} crumbs={pageCrumbs("Q&A")} title="Q&A">
			<Said>{WHAT}</Said>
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
			<OpenQuestions answer={answer} answering={answering} questions={open} />
			<BetweenAgents questions={agents} />
			<Answered questions={done} />
		</Page>
	);
};
