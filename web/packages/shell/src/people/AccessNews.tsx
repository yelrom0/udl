/**
 * The header's shield (45.46): the news about a person's access that they have not read yet. A
 * click lists it in plain words, so nobody has to guess what the icon wants; once read, it goes.
 */

import { HeaderPopout, Icon, TimeAgo } from "@udl/ui";
import { useEffect, useState } from "react";
import { useChanges } from "../plugins/changes";
import { said } from "./api";
import { accountCard, NEWS_HINT, NEWS_TITLE, newsBy, newsRemedy, newsWords } from "./notices";
import { usePeople } from "./store";

/** How many entries the pop-out lists before "and N more". */
const MOST = 5;

export function AccessNews() {
	const isPerson = usePeople((people) => people.viewer === "person");
	const notices = usePeople((people) => people.notices);
	const loadNotices = usePeople((people) => people.loadNotices);
	const markNoticesSeen = usePeople((people) => people.markNoticesSeen);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<string | null>(null);

	useEffect(() => {
		if (isPerson) {
			void loadNotices();
		}
	}, [isPerson, loadNotices]);
	// (News come to whichever workspace the page is in: they are the person's, 45.57.)
	useChanges(["access_notice"], () => {
		if (isPerson) {
			void loadNotices();
		}
	});

	const unread = notices?.filter((one) => !one.seen) ?? [];
	if (!isPerson || unread.length === 0) {
		return null;
	}

	const markRead = async (): Promise<void> => {
		setBusy(true);
		setProblem(null);
		try {
			await markNoticesSeen();
			if (usePeople.getState().notices?.every((one) => one.seen)) {
				// (The pop-out is gone with its button: the keyboard goes on from the page.)
				document.getElementById("main")?.focus({ preventScroll: true });
			}
		} catch (error) {
			setProblem(said(error));
		} finally {
			setBusy(false);
		}
	};

	const label = `${NEWS_TITLE}, ${unread.length} unread`;
	const more = unread.length - MOST;
	return (
		<HeaderPopout
			id="shell/access-news"
			label={label}
			panelLabel={NEWS_TITLE}
			badge={unread.length}
			tone="warning"
			icon={<Icon name="shield" className="size-4" />}
			onOpen={() => void loadNotices()}
		>
			<h2 className="px-2 pt-1 font-semibold">{NEWS_TITLE}</h2>
			<p className="px-2 pb-1 text-xs opacity-70">{NEWS_HINT}</p>
			{problem === null ? null : (
				<p role="alert" className="alert alert-error m-1 text-sm">
					{problem}
				</p>
			)}
			<ul>
				{unread.slice(0, MOST).map((one) => {
					const remedy = newsRemedy(one);
					return (
						<li key={one.id} className="px-2 py-1.5 text-sm">
							<p className="font-medium break-words">{newsWords(one)}</p>
							<p className="text-xs break-words opacity-70">
								{newsBy(one)} · <TimeAgo at={one.at} />
							</p>
							{remedy === null ? null : (
								<a className="link text-xs" href={remedy.href}>
									Not you? {remedy.to}
								</a>
							)}
						</li>
					);
				})}
			</ul>
			{more > 0 ? (
				<a className="link link-hover px-2 py-1 text-sm" href={accountCard("news")}>
					and {more} more
				</a>
			) : null}
			<div className="flex items-center justify-between gap-2 px-2 pt-1 pb-1">
				<button
					type="button"
					className="btn btn-sm btn-primary"
					disabled={busy}
					onClick={() => void markRead()}
				>
					Mark as read
				</button>
				<a className="link link-hover text-sm" href={accountCard("news")}>
					See all
				</a>
			</div>
		</HeaderPopout>
	);
}
