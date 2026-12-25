/**
 * The notification bell (29.16): how many things wait on a person — open questions (the blocking
 * ones first), To action items that are due, and pulls Ready to merge — with no badge at zero.
 * Clicking it opens a dropdown grouped by kind, each item a link to its page, and a link to the
 * inbox for the rest. The count is the inbox's own, so it moves on the events the inbox reads.
 */

import type { HeaderProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useState } from "react";
import { useInbox, usePageProject } from "./hooks";
import { KeyLink } from "./keyLink";
import type { Inbox } from "./model";
import { workspaceHref } from "./workspace";

/** What waits on a person, as the bell counts and lists it. */
interface Waiting {
	readonly questions: Inbox["questions"];
	readonly actions: Inbox["actions"];
	readonly ready: Inbox["merge"]["ready"];
	readonly answers: Inbox["answers"];
}

/** The lists, blocking questions first (as the inbox pins them). */
function waiting(inbox: Inbox): Waiting {
	const questions = inbox.questions
		.filter((one) => one.state === "open")
		.sort((one, two) => Number(two.blocking) - Number(one.blocking));
	return {
		questions: [...questions],
		actions: inbox.actions.filter((one) => one.when === "now"),
		ready: inbox.merge.ready,
		answers: inbox.answers,
	};
}

/** How many things wait: the lists added. */
function count(things: Waiting): number {
	return (
		things.questions.length + things.actions.length + things.ready.length + things.answers.length
	);
}

export const Bell: Component<HeaderProps> = ({ ctx }) => {
	const page = usePageProject(ctx, "bell", {}, false);
	const { inbox } = useInbox(
		ctx,
		undefined,
		page.project,
		page.loaded && page.error === null && !page.none,
	);
	const [open, setOpen] = useState(false);
	const things = inbox === null ? null : waiting(inbox);
	const total = things === null ? 0 : count(things);
	const label =
		total === 0
			? "Nothing waits on you"
			: `${total} ${total === 1 ? "thing waits" : "things wait"} on you`;
	return (
		<div className="dropdown dropdown-end">
			<button
				type="button"
				className="btn btn-sm btn-ghost"
				aria-label={label}
				title={label}
				aria-expanded={open}
				onClick={() => setOpen(!open)}
			>
				🔔{total > 0 && <span className="badge badge-sm badge-error">{total}</span>}
			</button>
			{open && things !== null && (
				<ul className="menu dropdown-content bg-base-200 rounded-box z-10 mt-2 w-72 p-2 shadow">
					{things.questions.length > 0 && (
						<li>
							<h3 className="menu-title">Questions</h3>
							<ul>
								{things.questions.map((one) => (
									<li key={one.key}>
										<KeyLink kind="question" label={one.key} title={one.title} />
									</li>
								))}
							</ul>
						</li>
					)}
					{things.actions.length > 0 && (
						<li>
							<h3 className="menu-title">To action</h3>
							<ul>
								{things.actions.map((one) => (
									<li key={one.key}>
										{one.task === null ? (
											one.title
										) : (
											<KeyLink kind="task" label={one.task} title={one.title} />
										)}
									</li>
								))}
							</ul>
						</li>
					)}
					{things.ready.length > 0 && (
						<li>
							<h3 className="menu-title">Ready to merge</h3>
							<ul>
								{things.ready.map((one) => (
									<li key={`${one.repo}#${one.number}`}>
										<a href={one.url}>{one.title}</a>
									</li>
								))}
							</ul>
						</li>
					)}
					{things.answers.length > 0 && (
						<li>
							<h3 className="menu-title">Answers</h3>
							<ul>
								{things.answers.map((one) => (
									<li key={one.run}>
										{one.owner_kind === "task" || one.owner_kind === "feature" ? (
											<KeyLink kind={one.owner_kind} label={one.owner_key} />
										) : (
											<span>
												{one.name} answered on {one.owner_key}
											</span>
										)}
									</li>
								))}
							</ul>
						</li>
					)}
					<li>
						<a href={workspaceHref("/ui/p/orch/inbox")}>The inbox</a>
					</li>
				</ul>
			)}
		</div>
	);
};
