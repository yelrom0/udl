/**
 * ------------
 * - page.tsx -
 * ------------
 *
 * The two pages 29.8 adds (29.1's screens): Ready to merge, and To action. Both read 28.4's
 * inbox, so both re-read on the same live events.
 */

import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useRef, useState } from "react";
import { pageCrumbs } from "../crumbs";
import { useInbox, useLocatedProject, usePageProject, useReading } from "../hooks";
import { LocatedChoice } from "../located";
import { inboxOf } from "../model";
import { Page, Said } from "../page";
import { findInRoot } from "../root";
import { Actions } from "./actions";
import { Merge } from "./merge";

/** What Ready to merge is for, in a line (29.1's screen). */
const WHAT = "What is ready to merge, and what only a person can do.";
/** And what To action is for: it has no merge list, so it does not talk about one. */
const ACTIONS = "What only a person can do: now, then after, then later.";

/** The empty inbox drawn when there is no project yet. */
const EMPTY_INBOX = inboxOf({});

/**
 * Ready to merge (29.8): ready now, numbered in merge order; coming soon with its blockers; held
 * with its reasons; and what merged lately. Above them the project's auto merge switch and its
 * merger (Q-8), and each row's Merge button, which asks which pull it is before it calls
 * `orch_merge` at the head the row was listed at.
 *
 * It reads 28.4's inbox rather than `orch_merge_list` alone, because the inbox carries the merge
 * list, the project, and the to-action list in one answer — and re-reads on the same live
 * events, so a merge lands without a reload.
 */
export const MergePageView: Component<RouteProps> = ({ ctx, search }) => {
	const page = usePageProject(ctx, "merge", search, true);
	const ready = page.loaded && page.error === null && !page.none;
	const { inbox: readInbox, error, refresh } = useInbox(ctx, undefined, page.project, ready);
	const inbox = page.none ? EMPTY_INBOX : readInbox;
	const shownError = page.none ? null : (page.error ?? error);
	const reading = useReading(inbox === null && shownError === null);
	// (A bell line to a pull lands here with its row in view: `#merge-<task>`.)
	const root = useRef<HTMLDivElement>(null);
	useEffect(() => {
		const hash = window.location.hash;
		if (inbox === null || !hash.startsWith("#merge-")) {
			return;
		}
		const found = findInRoot(root.current, decodeURIComponent(hash.slice(1)));
		found?.scrollIntoView({ block: "center" });
	}, [inbox]);

	if (shownError !== null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Ready to merge")} title="Ready to merge">
				<p className="text-error" role="alert">
					{shownError}
				</p>
			</Page>
		);
	}
	if (inbox === null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Ready to merge")} title="Ready to merge">
				{reading && <Said>Reading what waits on a person…</Said>}
			</Page>
		);
	}

	return (
		<Page ctx={ctx} crumbs={pageCrumbs("Ready to merge")} title="Ready to merge">
			<Said>{WHAT}</Said>
			<div className="grid gap-4 lg:grid-cols-2" ref={root}>
				<Merge
					ctx={ctx}
					key={inbox.project}
					merge={inbox.merge}
					project={inbox.project}
					refresh={refresh}
				/>
				<Actions
					actions={inbox.actions}
					ctx={ctx}
					key={inbox.project}
					project={inbox.project}
					refresh={refresh}
				/>
			</div>
		</Page>
	);
};

/**
 * To action (29.8): the same answer's action list, each with its result box and Done. It is the
 * inbox's list at full width rather than the strip the inbox shows.
 */
export const ActionsPageView: Component<RouteProps> = ({ ctx, search }) => {
	let hashKey = "";
	try {
		hashKey = decodeURIComponent(window.location.hash.slice(1));
	} catch {
		hashKey = "";
	}
	const pageProject = usePageProject(ctx, "actions", search, true);
	const [failedKey, setFailedKey] = useState("");
	const attempt = `action:${hashKey}:${(search.project ?? "").trim()}`;
	const failed = failedKey === attempt;
	const located = useLocatedProject(ctx, "action", hashKey, search, failed);
	const project =
		pageProject.error !== null
			? ""
			: located.project !== ""
				? located.project
				: pageProject.project;
	const none = pageProject.none;
	const ready = pageProject.loaded && pageProject.error === null && !located.choosing && !none;
	const { inbox: readInbox, error, refresh } = useInbox(ctx, undefined, project, ready);
	const inbox = none ? EMPTY_INBOX : readInbox;
	const shownError = none ? null : (pageProject.error ?? error);
	const reading = useReading(inbox === null && shownError === null);
	const hasAction = inbox?.actions.some((one) => one.key === hashKey) ?? false;
	useEffect(() => {
		if (
			hashKey !== "" &&
			inbox !== null &&
			!hasAction &&
			(pageProject.error === null || pageProject.errorCode === "does_not_exist")
		) {
			setFailedKey(attempt);
		}
	}, [hashKey, inbox, hasAction, attempt, pageProject.error, pageProject.errorCode]);
	const finishedHere =
		hashKey !== "" &&
		inbox !== null &&
		!hasAction &&
		located.found.some((one) => one.project === inbox.project);

	if (located.choosing && pageProject.error === null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("To action")} title="To action">
				<LocatedChoice ctx={ctx} kind="action" matches={located.matches} />
			</Page>
		);
	}
	if (shownError !== null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("To action")} title="To action">
				<p className="text-error" role="alert">
					{shownError}
				</p>
			</Page>
		);
	}
	if (inbox === null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("To action")} title="To action">
				{reading && <Said>Reading what waits on a person…</Said>}
			</Page>
		);
	}

	return (
		<Page ctx={ctx} crumbs={pageCrumbs("To action")} title="To action">
			<Said>{ACTIONS}</Said>
			{finishedHere && (
				<output className="text-sm opacity-70">{`${hashKey} isn't open any more.`}</output>
			)}
			<Actions
				actions={inbox.actions}
				ctx={ctx}
				key={inbox.project}
				project={inbox.project}
				refresh={refresh}
			/>
		</Page>
	);
};
