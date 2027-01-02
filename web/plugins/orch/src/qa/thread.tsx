import { TextBox } from "@udl/ui";
import type { UIContext } from "@udl/ui-sdk";
import { useEffect, useState } from "react";
import { setCurrentAbout } from "../chatLink";
import { forWhom } from "../forWhom";
import { Card } from "../inbox/cards";
import { messageOf } from "../json";
import { KeyLink } from "../keyLink";
import { Markdown } from "../markdown";
import type { QuestionThread } from "../model";
import { Comments, useCommentSource } from "../parts/comments";
import { RepoLink } from "../repoLink";
import { SettledSaid } from "../settled";
import { projectQuery } from "../stores/project";
import { workspaceHref } from "../workspace";
import { useAnswer } from "./useAnswer";

/** What the thread is given: the question with its thread, and what the page does with it. */
export interface ThreadProps {
	readonly ctx: UIContext;
	readonly found: QuestionThread;
	readonly project: string;
	/** Read it again: what the page asks after it wrote something (a reply, a close). */
	refresh(): Promise<void>;
}

/**
 * A question's own thread (29.7): what it asks, what it is about, what has been said, and what
 * it was answered with — with the answer, the follow-ups and the outcome in one place.
 */
export function QuestionThreadView({ ctx, found, project, refresh }: ThreadProps) {
	const { question, thread, tasks, features, notes } = found;
	const ownText = question.text !== "" ? question.text : question.title;
	const said = thread[0]?.text === ownText ? thread.slice(1) : thread;
	const { answering, refused, settled, undoing, told, answer, undo } = useAnswer(
		ctx,
		project,
		refresh,
	);
	const commentSource = useCommentSource(ctx, project);
	const [typing, setTyping] = useState<string | null>(null);
	const [typed, setTyped] = useState<string | null>(null);
	const [replyFailed, setReplyFailed] = useState<string | null>(null);
	const [saying, setSaying] = useState(false);
	const [outcome, setOutcome] = useState<string | null>(null);
	const [closeFailed, setCloseFailed] = useState<string | null>(null);
	const [closing, setClosing] = useState(false);

	const open = question.state === "open";
	useEffect(() => {
		setCurrentAbout(`question:${project}:${question.key}`);
		return () => setCurrentAbout(null);
	}, [project, question.key]);
	const busy = answering.has(question.key);

	/** A write of the page's: whether it worked, and a refusal is said, not swallowed. */
	const write = async (
		name: string,
		body: Record<string, string>,
		failed: (said: string) => void,
	): Promise<boolean> => {
		try {
			await ctx.call(name, { project, key: question.key, ...body });
			failed("");
			await refresh();
			return true;
		} catch (failure) {
			failed(messageOf(failure));
			return false;
		}
	};

	return (
		<article className="flex flex-col gap-4">
			<header className="flex flex-col gap-2">
				<div className="flex flex-wrap items-center gap-2 text-sm">
					<KeyLink kind="question" label={question.key} project={project} />
					<span className="badge badge-ghost badge-sm">{question.state}</span>
					{question.blocking && <span className="badge badge-error badge-sm">BLOCKING</span>}
					{question.escalated && <span className="badge badge-warning badge-sm">ESCALATED</span>}
				</div>
				<h2 className="text-xl font-semibold">{question.title}</h2>
				<RepoLink ctx={ctx} project={project} />
				<p className="text-xs opacity-70">
					{`asked by ${question.asked_by === "" ? "udl" : question.asked_by}${` · ${forWhom(question.to, question)}`}`}
				</p>
				{open && !question.for_me && (
					<p className="text-sm">
						{`This is ${forWhom(question.to, question)}. An answer from you is given in their place.`}
					</p>
				)}
			</header>

			{question.text !== "" && <Markdown ctx={ctx} project={project} text={question.text} />}

			<About features={features} project={project} task={question.task} tasks={tasks} />

			{question.answer !== null && question.answer !== "" && (
				<section
					aria-label="Answer"
					className={`card border border-base-content/20 border-l-4 border-l-success shadow-sm ${
						settled.has(question.key) ? "udl-lit" : "bg-base-100"
					}`}
				>
					<div className="card-body gap-2 p-4">
						<div className="flex flex-wrap items-center gap-2">
							<h3 className="flex-1 text-sm font-semibold">
								{question.answered_by !== null && question.answered_by !== ""
									? `Answered by ${question.answered_by}`
									: "Answered"}
							</h3>
							{question.state === "answered" && (
								<button
									className="btn btn-sm btn-outline"
									disabled={undoing.has(question.key)}
									onClick={() => {
										// (An answer in one's own words comes back into its box.)
										if (question.options.length === 0) {
											setTyped(question.answer);
										}
										undo(question);
									}}
									type="button"
								>
									{undoing.has(question.key) ? "Undoing…" : "Undo"}
								</button>
							)}
						</div>
						<Markdown ctx={ctx} project={project} text={question.answer} />
					</div>
				</section>
			)}

			{question.outcome !== null && question.outcome !== "" && (
				<div className="text-sm opacity-80">
					Closed: <Markdown ctx={ctx} project={project} text={question.outcome} />
				</div>
			)}

			{open &&
				(question.options.length > 0 ? (
					<div className="flex flex-wrap items-center gap-2">
						{question.options.map((option) => (
							<button
								className="btn btn-sm btn-outline"
								disabled={busy}
								key={option}
								onClick={() => {
									answer(question, option);
								}}
								type="button"
							>
								{option}
							</button>
						))}
						{busy && <span className="text-xs opacity-70">Answering…</span>}
					</div>
				) : (
					// (A question that offers no options is answered in its own words: the same
					// `orch_answer`, with what was typed.)
					<form
						className="flex flex-col gap-2"
						onSubmit={(event) => {
							event.preventDefault();
							const said = typed ?? "";
							if (said.trim() === "" || busy) {
								return;
							}
							answer(question, said.trim());
						}}
					>
						<label className="text-sm">
							Answer
							<TextBox
								className="textarea textarea-bordered w-full"
								rows={3}
								value={typed ?? ""}
								onText={setTyped}
							/>
						</label>
						<div className="flex items-center gap-2">
							<button className="btn btn-sm" disabled={busy} type="submit">
								Answer
							</button>
							{busy && <span className="text-xs opacity-70">Answering…</span>}
						</div>
					</form>
				))}

			{refused !== null && (
				<p className="alert alert-error alert-soft text-sm" role="alert">
					{refused}
				</p>
			)}
			<SettledSaid text={told} />

			<Card count={said.length} title="Thread">
				{said.length === 0 ? (
					<p className="text-sm opacity-70">Nothing has been said yet.</p>
				) : (
					<ul className="flex flex-col gap-3">
						{said.map((one, index) => (
							<li className="flex flex-col gap-1" key={`${one.at}-${index}`}>
								<span className="text-xs opacity-70">{one.author}</span>
								<Markdown ctx={ctx} project={project} text={one.text} />
							</li>
						))}
					</ul>
				)}
			</Card>

			{open && (
				<>
					<form
						className="flex flex-col gap-2"
						onSubmit={(event) => {
							event.preventDefault();
							const said = typing ?? "";
							if (said.trim() === "") {
								return;
							}
							setSaying(true);
							void (async () => {
								if (await write("orch_reply", { text: said }, setReplyFailed)) {
									setTyping(null);
								}
								setSaying(false);
							})();
						}}
					>
						<label className="text-sm">
							Follow up
							<TextBox
								className="textarea textarea-bordered w-full"
								rows={3}
								value={typing ?? ""}
								onText={setTyping}
							/>
						</label>
						{replyFailed !== null && replyFailed !== "" && (
							<p className="text-sm text-error" role="alert">
								{replyFailed}
							</p>
						)}
						<button className="btn btn-sm" disabled={saying} type="submit">
							{saying ? "Saying…" : "Say it"}
						</button>
					</form>

					<form
						className="flex flex-col gap-2"
						onSubmit={(event) => {
							event.preventDefault();
							const said = outcome ?? "";
							if (said.trim() === "") {
								return;
							}
							setClosing(true);
							void (async () => {
								if (await write("orch_close_question", { outcome: said }, setCloseFailed)) {
									setOutcome(null);
								}
								setClosing(false);
							})();
						}}
					>
						<label className="text-sm">
							Close with outcome
							<input
								className="input input-bordered w-full"
								value={outcome ?? ""}
								onChange={(event) => {
									setOutcome(event.target.value);
								}}
							/>
						</label>
						{closeFailed !== null && closeFailed !== "" && (
							<p className="text-sm text-error" role="alert">
								{closeFailed}
							</p>
						)}
						<button className="btn btn-sm btn-outline" disabled={closing} type="submit">
							{closing ? "Closing…" : "Close"}
						</button>
					</form>
				</>
			)}

			<Comments
				ctx={ctx}
				id="notes"
				item={`question:${project}:${question.key}`}
				notes={notes}
				project={project}
				spec={question.text}
				onAdd={async (note) => {
					await ctx.call("orch_add_note", {
						owner_kind: "question",
						owner: question.key,
						project,
						...note,
					});
					await refresh();
				}}
				onRetryMention={async (run) => {
					await ctx.call("orch_retry_mention", { run });
					await refresh();
				}}
				onStopMention={async (run) => {
					await ctx.call("orch_stop_mention", { run });
					await refresh();
				}}
				page="qa"
				source={commentSource}
			/>

			<footer className="text-xs opacity-60">
				<a className="link" href={workspaceHref(`/ui/p/orch/questions${projectQuery(project)}`)}>
					All questions
				</a>
			</footer>
		</article>
	);
}

/** What a question is about: the task it was asked in, the other tasks it names, and the
 * features it is about — each a link to its own page. */
function About({
	tasks,
	features,
	task,
	project,
}: {
	readonly tasks: readonly string[];
	readonly features: readonly string[];
	readonly task: string | null;
	readonly project: string;
}) {
	if (task === null && tasks.length === 0 && features.length === 0) {
		return null;
	}
	const others = tasks.filter((one) => one !== task);
	return (
		<div className="flex flex-wrap items-center gap-2 text-xs opacity-70">
			<span>about</span>
			{task !== null && <KeyLink kind="task" label={task} project={project} />}
			{others.map((one) => (
				<KeyLink key={`t-${one}`} kind="task" label={one} project={project} />
			))}
			{features.map((one) => (
				<KeyLink key={`f-${one}`} kind="feature" label={one} project={project} />
			))}
		</div>
	);
}
