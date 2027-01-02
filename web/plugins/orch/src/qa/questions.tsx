import { whom } from "../forWhom";
import { Card } from "../inbox/cards";
import { Pinned, type QuestionProps, QuestionRow, threadOf } from "../inbox/questions";
import { KeyLink } from "../keyLink";
import { Markdown } from "../markdown";
import type { Question } from "../model";

/**
 * One answered question, in the answered card: what it asked, what was decided, and by whom.
 * The thread has the rest (29.7's screen: "the answered ones with their outcomes").
 */
export function AnsweredRow({ question }: { readonly question: Question }) {
	const outcome = question.outcome ?? question.answer ?? "";
	return (
		<li className="flex flex-col gap-1 border-base-content/10 border-b py-2 last:border-b-0">
			<div className="flex flex-wrap items-center gap-2 text-sm">
				<KeyLink kind="question" label={question.key} project={question.project} />
				<span className="badge badge-ghost badge-sm">{question.state}</span>
				{question.task !== null && (
					<KeyLink kind="task" label={question.task} project={question.project} />
				)}
			</div>
			<a className="font-medium link link-hover" href={threadOf(question.key, question.project)}>
				{question.title}
			</a>
			{outcome !== "" && (
				<div className="text-sm opacity-80">
					{question.answered_by !== null && question.answered_by !== ""
						? `${question.answered_by}: `
						: ""}
					<Markdown lines={3} text={outcome} />
				</div>
			)}
		</li>
	);
}

/** What others are asked, an agent by another or a person (45.55): it does not wait for the one who
 * reads it, so it is not pinned, not counted, and has no answer buttons. Its thread is a click
 * away. Nothing when there is none. */
export function OfOthers({ questions }: { readonly questions: readonly Question[] }) {
	if (questions.length === 0) {
		return null;
	}
	return (
		<Card count={questions.length} title="Asked of others">
			<p className="text-sm opacity-70">These wait for somebody else, not for you.</p>
			<ul className="flex flex-col">
				{questions.map((question) => (
					<li
						className="flex flex-col gap-1 border-base-content/10 border-b py-2 last:border-b-0"
						key={question.key}
					>
						<div className="flex flex-wrap items-center gap-2 text-sm">
							<KeyLink kind="question" label={question.key} project={question.project} />
							{question.task !== null && (
								<KeyLink kind="task" label={question.task} project={question.project} />
							)}
						</div>
						<a
							className="font-medium link link-hover"
							href={threadOf(question.key, question.project)}
						>
							{question.title}
						</a>
						<span className="text-xs opacity-70">
							{`${question.asked_by || "An agent"} waits for an answer from ${whom(question.to)}`}
						</span>
					</li>
				))}
			</ul>
		</Card>
	);
}

/**
 * Every answered or closed question, in one card: what was decided, in a line each. What was
 * answered a moment ago (`justNow` of them) still stands where it was asked (45.45).
 */
export function Answered({
	questions,
	justNow,
}: {
	readonly questions: readonly Question[];
	readonly justNow: number;
}) {
	return (
		<Card count={questions.length} title="Answered">
			{questions.length === 0 ? (
				<p className="text-sm opacity-70">
					{justNow === 0 ? "Nothing has been answered yet." : "Nothing else has been answered yet."}
				</p>
			) : (
				<ul className="flex flex-col">
					{questions.map((question) => (
						<AnsweredRow key={question.key} question={question} />
					))}
				</ul>
			)}
		</Card>
	);
}

/**
 * The open questions (29.7): the blocking ones pinned first, then the rest in one card, then
 * what has been answered. The question components are 29.3's (the inbox draws the same ones), so
 * a question is drawn once in the plugin.
 */
export function OpenQuestions({
	questions,
	...answers
}: Omit<QuestionProps, "question"> & {
	readonly questions: readonly Question[];
}) {
	const waiting = (one: Question): boolean => !answers.settled.has(one.key);
	const blocking = questions.filter((one) => one.blocking);
	const rest = questions.filter((one) => !one.blocking);
	return (
		<>
			{blocking.map((question) => (
				<Pinned key={question.key} question={question} {...answers} />
			))}
			<Card count={rest.filter(waiting).length} title="Being asked">
				{rest.length === 0 ? (
					<p className="text-sm opacity-70">
						{blocking.length === 0 ? "Nothing is being asked." : "Nothing else is waiting."}
					</p>
				) : (
					<ul className="flex flex-col">
						{rest.map((question) => (
							<QuestionRow key={question.key} question={question} {...answers} />
						))}
					</ul>
				)}
			</Card>
		</>
	);
}
