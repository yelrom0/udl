import { forWhom } from "../forWhom";
import { KeyLink } from "../keyLink";
import { Markdown } from "../markdown";
import type { Question } from "../model";
import { type Settled, SettledRow } from "../settled";
import { projectQuery } from "../stores/project";
import { workspaceHref } from "../workspace";

/** What a question's card is given: the question, and what answering it does. */
export interface QuestionProps {
	readonly question: Question;
	/** The keys of the questions being answered, one per answer in flight (so their buttons say
	 * so and take no click). */
	readonly answering: ReadonlySet<string>;
	/** What was answered on this page a moment ago, by key: such a question says so, with Undo
	 * (45.45). */
	readonly settled: ReadonlyMap<string, Settled<Question>>;
	/** The questions whose answer is being taken back. */
	readonly undoing: ReadonlySet<string>;
	answer(question: Question, choice: string, byKeyboard: boolean): void;
	undo(question: Question): void;
	gone(key: string): void;
}

/** Where a question's own thread is. */
export function threadOf(key: string, project = ""): string {
	const path = workspaceHref(`/ui/p/orch/questions/${encodeURIComponent(key)}`);
	return `${path}${projectQuery(project)}`;
}

/** What a question is, in its own line: its key, and whether it blocks. */
function Head({ question }: { readonly question: Question }) {
	return (
		<div className="flex flex-wrap items-center gap-2 text-sm">
			<KeyLink kind="question" label={question.key} project={question.project} />
			{question.blocking && <span className="badge badge-error badge-sm">BLOCKING</span>}
		</div>
	);
}

/** Who asked it and of whom, and what it is about. */
function About({ question }: { readonly question: Question }) {
	return (
		<div className="flex flex-wrap items-center gap-2 text-xs opacity-70">
			{question.asked_by !== "" && <span>{`asked by ${question.asked_by}`}</span>}
			<span>{forWhom(question.to, question)}</span>
			{question.task !== null && (
				<KeyLink kind="task" label={question.task} project={question.project} />
			)}
		</div>
	);
}

/** The buttons a question offers: one click per option, or the thread when it offers none. */
function Answers({
	question,
	answering,
	answer,
}: Pick<QuestionProps, "answer" | "answering" | "question">) {
	const busy = answering.has(question.key);
	if (question.options.length === 0) {
		return (
			<a className="link text-sm" href={threadOf(question.key, question.project)}>
				Open thread
			</a>
		);
	}
	return (
		<div className="flex flex-wrap items-center gap-2">
			{question.options.map((option) => (
				<button
					className="btn btn-sm btn-outline"
					disabled={busy}
					key={option}
					onClick={(event) => {
						// (A click that no pointer made is the keyboard's.)
						answer(question, option, event.detail === 0);
					}}
					type="button"
				>
					{option}
				</button>
			))}
			{busy && <span className="text-xs opacity-70">Answering…</span>}
			<a className="btn btn-ghost btn-sm" href={threadOf(question.key, question.project)}>
				Open thread
			</a>
		</div>
	);
}

/** A question that was answered a moment ago, where it stood (45.45). */
function JustAnswered({
	as,
	question,
	row,
	undoing,
	undo,
	gone,
}: Pick<QuestionProps, "gone" | "question" | "undo" | "undoing"> & {
	readonly as: "li" | "section";
	readonly row: Settled<Question>;
}) {
	return (
		<SettledRow
			as={as}
			busy={undoing.has(question.key)}
			byKeyboard={row.byKeyboard}
			id={question.key}
			onGone={() => {
				gone(question.key);
			}}
			onUndo={() => {
				undo(question);
			}}
			said={row.said}
		>
			<KeyLink kind="question" label={question.key} project={question.project} />
			<a
				className="min-w-0 flex-1 basis-40 link link-hover"
				href={threadOf(question.key, question.project)}
			>
				{question.title}
			</a>
		</SettledRow>
	);
}

/**
 * A blocking question, pinned on top of the questions (29.3): what it asks, who asked it, what it is
 * about, and its options as one-click answers.
 */
export function Pinned({ question, answering, answer, settled, ...rest }: QuestionProps) {
	const row = settled.get(question.key);
	if (row !== undefined) {
		return <JustAnswered as="section" question={question} row={row} {...rest} />;
	}
	return (
		<section
			aria-label="Blocking"
			className="card border border-base-content/20 border-l-4 border-l-error bg-base-100 shadow-sm"
		>
			<div className="card-body gap-3 p-4">
				<Head question={question} />
				<a
					className="text-lg font-semibold link link-hover"
					href={threadOf(question.key, question.project)}
				>
					{question.title}
				</a>
				{question.text !== "" && question.text !== question.title && (
					<div className="text-sm opacity-80">
						<Markdown compact lines={3} text={question.text} />
					</div>
				)}
				<About question={question} />
				<Answers answer={answer} answering={answering} question={question} />
			</div>
		</section>
	);
}

/** One open question, in the questions card: what it asks, who asked it, and how to answer. */
export function QuestionRow({ question, answering, answer, settled, ...rest }: QuestionProps) {
	const row = settled.get(question.key);
	if (row !== undefined) {
		return <JustAnswered as="li" question={question} row={row} {...rest} />;
	}
	return (
		<li className="flex flex-col gap-1 border-base-content/10 border-b py-2 last:border-b-0">
			<Head question={question} />
			<a className="font-medium link link-hover" href={threadOf(question.key, question.project)}>
				{question.title}
			</a>
			<About question={question} />
			{question.options.length > 0 && (
				<Answers answer={answer} answering={answering} question={question} />
			)}
		</li>
	);
}
