import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import type { Entry } from "../contents";
import { trail } from "../crumbs";
import { ASKING, Asking, ELSEWHERE, Elsewhere, useAsking, useElsewhere } from "../elsewhere";
import { useInbox, usePageProject, useReading, useWho } from "../hooks";
import { KeyLink } from "../keyLink";
import { inboxOf, type MentionAnswer } from "../model";
import { Page, Said } from "../page";
import { Contents, entryOf, Section } from "../sections";
import { WhoSwitch } from "../whoSwitch";
import { workspaceHref } from "../workspace";
import { AgentsStrip } from "./agents";
import { ago } from "./ago";
import { MergeCard } from "./merge";
import { useNow } from "./now";

/** What the inbox is made of, in its order (29.14's contents list): only what it draws. */
function entriesOf(
	asking: boolean,
	elsewhere: boolean,
	agents: boolean,
	answers: boolean,
): readonly Entry[] {
	return [
		...(asking ? [entryOf("asking", ASKING)] : []),
		...(elsewhere ? [entryOf("elsewhere", ELSEWHERE)] : []),
		...(answers ? [entryOf("answers", "Answers")] : []),
		...(agents ? [entryOf("agents", "Agents")] : []),
		entryOf("merge", "Ready to merge"),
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

/** What the inbox is for, in a line, and where the rest of what waits is (45.42). */
function What() {
	return (
		<Said>
			Pull requests ready to merge, and answers to what you asked.{" "}
			<a className="link" href={workspaceHref("/ui/p/orch/questions")}>
				Questions
			</a>{" "}
			and{" "}
			<a className="link" href={workspaceHref("/ui/p/orch/actions")}>
				to-dos
			</a>{" "}
			have pages of their own.
		</Said>
	);
}

/** The inbox with nothing in it (when there is no project yet). */
const EMPTY_INBOX = inboxOf({});

/**
 * The inbox (29.3): the home route. What the bell counts is here (45.42): the answers to what a
 * person asked, and the pulls ready to merge, of this project and of the others; the person's
 * chats that ask for permission, in every workspace (45.57); and a strip that
 * says what every agent is on. Questions and to-dos have icons and pages of their own, so they
 * are not listed a second time.
 */
export const InboxPage: Component<RouteProps> = ({ ctx, search }) => {
	const page = usePageProject(ctx, "inbox", search, true);
	const [who, setWho] = useWho(page.project);
	const ready = page.loaded && page.error === null && !page.none;

	const { inbox: readInbox, error } = useInbox(ctx, who, page.project, ready);
	const inbox = page.none ? EMPTY_INBOX : readInbox;
	const now = useNow();
	const asking = useAsking();
	const elsewhere = useElsewhere(page.project);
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

	return (
		<Page ctx={ctx} crumbs={trail()} title="Inbox">
			<What />
			<WhoSwitch onChoose={setWho} shown={who ?? inbox.who} />
			<Contents
				entries={entriesOf(
					asking.lines.length > 0,
					elsewhere.lines.length > 0 || elsewhere.failed.length > 0,
					inbox.agents.length > 0,
					inbox.answers.length > 0,
				)}
				page="inbox"
			/>
			<Asking page="inbox" />
			<Elsewhere page="inbox" project={page.project} />
			<AnswersCard answers={inbox.answers} now={now} />
			<AgentsStrip agents={inbox.agents} />
			<MergeCard merge={inbox.merge} />
			<footer className="text-xs opacity-60">{`Updated ${ago(inbox.updated_at, now)}`}</footer>
		</Page>
	);
};
