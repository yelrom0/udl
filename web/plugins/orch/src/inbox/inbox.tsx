import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useState } from "react";
import type { Entry } from "../contents";
import { trail } from "../crumbs";
import { ELSEWHERE, Elsewhere, useElsewhere } from "../elsewhere";
import { useInbox, usePageProject, useReading } from "../hooks";
import { KeyLink } from "../keyLink";
import { inboxOf, type MentionAnswer } from "../model";
import { Page, Said } from "../page";
import { useAnswer } from "../qa/useAnswer";
import { Contents, entryOf, Section } from "../sections";
import { ActionsCard } from "./actions";
import { AgentsStrip } from "./agents";
import { ago } from "./ago";
import { Counts } from "./cards";
import { MergeCard } from "./merge";
import { useNow } from "./now";
import { Pinned, Questions } from "./questions";

/**
 * What the inbox is made of, in its order (29.14's contents list): only what it draws — a
 * blocking question is a section of its own, and the agents' strip says so only when it has one.
 */
function entriesOf(
	blocking: boolean,
	elsewhere: boolean,
	agents: boolean,
	answers: boolean,
): readonly Entry[] {
	return [
		...(blocking ? [entryOf("questions", "Questions")] : []),
		...(elsewhere ? [entryOf("elsewhere", ELSEWHERE)] : []),
		...(answers ? [entryOf("answers", "Answers")] : []),
		...(agents ? [entryOf("agents", "Agents")] : []),
		entryOf("merge", "Ready to merge"),
		entryOf("asked", "Asked"),
		entryOf("actions", "To action"),
	];
}

/** Where an answer's item is, when it is a page of the orch plugin. */
function AnswerItem({ answer }: { readonly answer: MentionAnswer }) {
	if (answer.owner_kind === "task" || answer.owner_kind === "feature") {
		return <KeyLink kind={answer.owner_kind} label={answer.owner_key} project={answer.project} />;
	}
	if (answer.owner_kind === "question") {
		return <KeyLink kind="question" label={answer.owner_key} project={answer.project} />;
	}
	return <span className="font-mono">{answer.owner_key}</span>;
}

/** Answers to this person's mentions, waiting to be seen (66.2). */
function AnswersCard({
	answers,
	now,
}: {
	readonly answers: readonly MentionAnswer[];
	readonly now: number;
}) {
	if (answers.length === 0) return null;
	return (
		<Section id="answers" page="inbox" title="Answers">
			<ul className="flex flex-col gap-2">
				{answers.map((answer) => (
					<li className="flex flex-wrap items-baseline gap-2 text-sm" key={answer.run}>
						<span>{`${answer.name} answered on`}</span>
						<AnswerItem answer={answer} />
						<span className="text-xs opacity-70">{ago(answer.at, now)}</span>
					</li>
				))}
			</ul>
		</Section>
	);
}

/** What the inbox is for, in a line (29.1's screen). */
const WHAT = "What needs you: questions, PRs ready to merge, and things only a person can do.";

/** The inbox with nothing in it (when there is no project yet). */
const EMPTY_INBOX = inboxOf({});

/**
 * The inbox (29.3): the home route, and the one page a person reads first.
 *
 * The blocking questions are pinned on top, each with its options as one click; the three counts
 * (28.4's three lists) say what is behind them; the agents strip says what every agent is on;
 * and the merge, questions and to-action cards hold the rest. Answering calls `orch_answer`, then
 * reads the inbox again, so the question leaves and its button comes back at once — without
 * waiting for `orch.question.answered` (28.5) to arrive.
 */
export const InboxPage: Component<RouteProps> = ({ ctx, search }) => {
	const [who, setWho] = useState<"me" | "all" | undefined>(undefined);
	const page = usePageProject(ctx, "inbox", search, true);
	const ready = page.loaded && page.error === null && !page.none;
	useEffect(() => {
		void page.project;
		setWho(undefined);
	}, [page.project]);

	const { inbox: readInbox, error, refresh } = useInbox(ctx, who, page.project, ready);
	const inbox = page.none ? EMPTY_INBOX : readInbox;
	const now = useNow();
	const elsewhere = useElsewhere(page.project);
	// (29.3's handler, shared with 29.7's page: one place decides what answering does. It is
	// called before the early returns below — a hook is called every draw or none.)
	const { answering, refused, answer } = useAnswer(
		ctx,
		page.project !== "" ? page.project : (inbox?.project ?? ""),
		refresh,
	);
	const shownError = page.none ? null : (page.error ?? error);
	const reading = useReading(inbox === null && shownError === null);

	if (shownError !== null) {
		return (
			<Page ctx={ctx} crumbs={trail()} title="Inbox">
				<p className="text-error" role="alert">
					{shownError}
				</p>
			</Page>
		);
	}
	if (inbox === null) {
		return (
			<Page ctx={ctx} crumbs={trail()} title="Inbox">
				{reading && <Said>Reading what waits on a person…</Said>}
			</Page>
		);
	}

	const blocking = inbox.questions.filter((one) => one.blocking);
	const rest = inbox.questions.filter((one) => !one.blocking);
	const actions = inbox.actions;
	const shown = who ?? inbox.who;
	return (
		<Page ctx={ctx} crumbs={trail()} title="Inbox">
			<Said>{WHAT}</Said>
			<div className="flex gap-1">
				<button
					type="button"
					className="btn btn-xs btn-ghost"
					aria-pressed={shown === "me"}
					onClick={() => setWho("me")}
				>
					Mine
				</button>
				<button
					type="button"
					className="btn btn-xs btn-ghost"
					aria-pressed={shown === "all"}
					onClick={() => setWho("all")}
				>
					All
				</button>
			</div>
			<Contents
				entries={entriesOf(
					blocking.length > 0,
					elsewhere.lines.length > 0 || elsewhere.failed.length > 0,
					inbox.agents.length > 0,
					inbox.answers.length > 0,
				)}
				page="inbox"
			/>
			{blocking.length > 0 && (
				<Section id="questions" page="inbox" title="Questions">
					{blocking.map((question) => (
						<Pinned answer={answer} answering={answering} key={question.key} question={question} />
					))}
				</Section>
			)}
			<Elsewhere page="inbox" project={page.project} />
			<Counts
				after={actions.filter((one) => one.when === "after").length}
				blocking={blocking.length}
				coming={inbox.merge.coming.length}
				held={inbox.merge.held.length}
				later={actions.filter((one) => one.when === "later").length}
				now={actions.filter((one) => one.when === "now").length}
				questions={inbox.questions.length}
				ready={inbox.merge.ready.length}
			/>
			<AnswersCard answers={inbox.answers} now={now} />
			<AgentsStrip agents={inbox.agents} />
			{refused !== null && (
				<p className="alert alert-error alert-soft text-sm" role="alert">
					{refused}
				</p>
			)}
			<div className="grid gap-4 lg:grid-cols-2">
				<MergeCard merge={inbox.merge} />
				<div className="flex flex-col gap-4">
					<Questions answer={answer} answering={answering} questions={rest} />
					<ActionsCard actions={actions} project={inbox.project} />
				</div>
			</div>
			<footer className="text-xs opacity-60">{`Updated ${ago(inbox.updated_at, now)}`}</footer>
		</Page>
	);
};
