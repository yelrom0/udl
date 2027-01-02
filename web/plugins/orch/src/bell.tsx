/**
 * The notification bell (29.16, 45.17), and the questions (45.28) and actions (45.36) icons
 * beside it: how many things wait on a person across every workspace they may open, with no
 * badge at zero. Open questions asked of people and To action items due have an icon each; the
 * bell counts the rest (45.42): pulls Ready to merge, answers to what a person asked, and chats
 * of theirs that ask for permission (45.57), which it opens beside the page. One pop-out
 * component draws all three, so long-text fixes hold for each. What is read here is what
 * the pages say waits in a person's other projects (45.41).
 */

import { HeaderPopout } from "@udl/ui";
import type { HeaderProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { type ReactNode, useEffect } from "react";
import { setPlace, showInPanel, subscribeOpenChat, takeChatFromAddress } from "./chatLink";
import { setQuestionCounts } from "./navCount";
import { selectedProject } from "./stores/project";
import {
	isNotification,
	openWorkspace,
	shareWaiting,
	useWaiting,
	type WaitingState,
} from "./waiting";
import { Unread, WaitingLines } from "./waitingLines";
import { workspaceHrefIn, workspaceProjectHref } from "./workspace";

/** How many lines a pop-out shows before "and N more". */
const MOST = 30;

/** An outline icon (lucide's paths), drawn as the shell's `Icon` draws its own. */
function Outline({ children }: { readonly children: ReactNode }) {
	return (
		<svg
			aria-hidden="true"
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			strokeWidth={2}
			strokeLinecap="round"
			strokeLinejoin="round"
			className="size-4"
		>
			{children}
		</svg>
	);
}

/** lucide's `bell`. */
const BELL = (
	<Outline>
		<path d="M10.268 21a2 2 0 0 0 3.464 0" />
		<path d="M3.262 15.326A1 1 0 0 0 4 17h16a1 1 0 0 0 .74-1.673C19.41 13.956 18 12.499 18 8A6 6 0 0 0 6 8c0 4.499-1.411 5.956-2.738 7.326" />
	</Outline>
);

/** lucide's `message-circle-question-mark`. */
const QUESTIONS = (
	<Outline>
		<path d="M2.992 16.342a2 2 0 0 1 .094 1.167l-1.065 3.29a1 1 0 0 0 1.236 1.168l3.413-.998a2 2 0 0 1 1.099.092 10 10 0 1 0-4.777-4.719" />
		<path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3" />
		<path d="M12 17h.01" />
	</Outline>
);

/** lucide's `list-checks`, which To action has in the menu. */
const ACTIONS = (
	<Outline>
		<path d="M13 5h8" />
		<path d="M13 12h8" />
		<path d="M13 19h8" />
		<path d="m3 17 2 2 4-4" />
		<path d="m3 7 2 2 4-4" />
	</Outline>
);

/** A link under a pop-out's lines. */
function Foot({ href, children }: { readonly href: string; readonly children: ReactNode }) {
	return (
		<ul className="flex w-full min-w-0 flex-col">
			<li className="min-w-0">
				<a href={href} className="block px-2 py-1 text-sm hover:bg-base-300">
					{children}
				</a>
			</li>
		</ul>
	);
}

/** One icon with its number, and the list it opens. */
function Waiting({
	id,
	icon,
	label,
	panelLabel,
	none,
	waiting,
	moreHref,
	all,
	allHref,
}: {
	readonly id: string;
	readonly icon: ReactNode;
	/** The button's name, with the count in words. */
	readonly label: string;
	readonly panelLabel: string;
	/** What it says when nothing waits. */
	readonly none: string;
	readonly waiting: WaitingState;
	/** Where "and N more" goes. */
	readonly moreHref: string;
	/** The last link: its words, and where it goes. */
	readonly all: string;
	readonly allHref: string;
}) {
	const { lines, workspaces, failed, loaded } = waiting;
	const more = lines.length - MOST;
	return (
		<HeaderPopout
			id={id}
			label={lines.length === 0 ? none : label}
			panelLabel={panelLabel}
			badge={lines.length}
			icon={icon}
		>
			{loaded && lines.length === 0 && <p className="px-2 py-1 text-sm opacity-70">{none}</p>}
			<WaitingLines lines={lines.slice(0, MOST)} workspaces={workspaces} />
			<Unread workspaces={failed} />
			{more > 0 && <Foot href={moreHref}>and {more} more</Foot>}
			<Foot href={allHref}>{all}</Foot>
		</HeaderPopout>
	);
}

export const Bell: Component<HeaderProps> = ({ ctx }) => {
	const waiting = useWaiting(ctx);
	useEffect(() => {
		shareWaiting(waiting);
		setQuestionCounts(
			ctx,
			waiting.lines.filter((one) => one.kind === "question"),
		);
	}, [ctx, waiting]);
	useEffect(() => () => shareWaiting(null), []);
	useEffect(() => {
		const open = (chat: string): void => {
			showInPanel(chat);
			setPlace(chat, "panel");
			ctx.openPanel?.("orch/chat");
		};
		const fromAddress = (): void => {
			const chat = takeChatFromAddress();
			if (chat !== null) {
				open(chat);
			}
		};
		fromAddress();
		window.addEventListener("hashchange", fromAddress);
		const stop = subscribeOpenChat(open);
		return () => {
			window.removeEventListener("hashchange", fromAddress);
			stop();
		};
	}, [ctx]);

	const here = openWorkspace();
	const of = (isMine: (kind: string) => boolean): WaitingState => ({
		...waiting,
		lines: waiting.lines.filter((one) => isMine(one.kind)),
	});
	const notifications = of(isNotification);
	const questions = of((kind) => kind === "question");
	const actions = of((kind) => kind === "action");
	const first = notifications.lines[0];
	const total = notifications.lines.length;
	const asked = questions.lines.length;
	const due = actions.lines.length;
	const chosen = selectedProject();
	const allQuestions = workspaceProjectHref(here, "/p/orch/questions", chosen);
	const allActions = workspaceProjectHref(here, "/p/orch/actions", chosen);

	return (
		<div className="flex items-center gap-[var(--udl-header-gap,0.5rem)]">
			<Waiting
				id="bell"
				icon={BELL}
				label={`${total} ${total === 1 ? "notification" : "notifications"}`}
				panelLabel="Notifications"
				none="No notifications"
				waiting={notifications}
				moreHref={workspaceProjectHref(
					first?.workspace ?? here,
					"/p/orch/inbox",
					first?.project ?? "",
				)}
				all="The inbox"
				allHref={workspaceHrefIn(here, "/p/orch/inbox")}
			/>
			<Waiting
				id="questions"
				icon={QUESTIONS}
				label={`${asked} ${asked === 1 ? "question waits" : "questions wait"} for an answer`}
				panelLabel="Questions"
				none="No questions wait for an answer"
				waiting={questions}
				moreHref={allQuestions}
				all="All questions"
				allHref={allQuestions}
			/>
			<Waiting
				id="actions"
				icon={ACTIONS}
				label={`${due} ${due === 1 ? "thing" : "things"} for you to do`}
				panelLabel="To action"
				none="Nothing for you to do"
				waiting={actions}
				moreHref={allActions}
				all="All actions"
				allHref={allActions}
			/>
		</div>
	);
};
