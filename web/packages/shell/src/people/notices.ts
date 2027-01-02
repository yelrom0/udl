/**
 * The news about a person's access (32.28, 45.46) in words: what the header's shield lists and
 * what the account page's card lists, said the same way in both.
 */

import { basePath } from "../workspace";
import type { AccessNoticeInfo } from "./api";

/** What both lists are called. */
export const NEWS_TITLE = "News about your access";

/** What both lists say first: an entry is news, not a request. */
export const NEWS_HINT = "Nothing to do if you recognise these.";

/** The account page's cards that an address can name (`/account#sessions`). */
export const ACCOUNT_CARDS = {
	news: "access-news",
	password: "password",
	sessions: "sessions",
} as const;

const WORDS: Readonly<Record<string, string>> = {
	passkey_added: "A passkey was added",
	passkey_removed: "A passkey was removed",
	sign_in_reset: "Your sign-in was reset",
	member_added: "You were added to a workspace",
	role_changed: "Your role in a workspace changed",
	member_removed: "You were removed from a workspace",
	hub_admin_given: "You were made a hub admin",
	hub_admin_taken: "Your hub admin rights were taken away",
	signed_in_elsewhere: "Another device was signed in to your account",
	password_added: "A password was added to your account",
};

/** What happened, with the workspace when it was about one. */
export function newsWords(one: AccessNoticeInfo): string {
	const words = WORDS[one.what] ?? one.what;
	return one.workspace === null ? words : `${words}: ${one.workspace}`;
}

/** Who did it ("By alice"), or the device that signed in ("With Firefox on Linux"). */
export function newsBy(one: AccessNoticeInfo): string {
	return `${one.what === "signed_in_elsewhere" ? "With" : "By"} ${one.by}`;
}

/** One entry in a sentence of its own, for a screen reader. */
export function newsSentence(one: AccessNoticeInfo, when: string): string {
	const by = one.what === "signed_in_elsewhere" ? "with" : "by";
	return `${newsWords(one)}, ${by} ${one.by}, ${when}${one.seen ? "" : ", unread"}`;
}

/** The address of one of the account page's cards. */
export function accountCard(card: keyof typeof ACCOUNT_CARDS): string {
	return `${basePath()}/account#${ACCOUNT_CARDS[card]}`;
}

/** Where a person goes who doesn't recognise an entry, when there is something to end or change. */
export function newsRemedy(one: AccessNoticeInfo): { href: string; to: string } | null {
	if (one.what === "signed_in_elsewhere") {
		return { href: accountCard("sessions"), to: "End that session" };
	}
	if (one.what === "password_added") {
		return { href: accountCard("password"), to: "Look at your password" };
	}
	return null;
}
