import { create } from "zustand";
import { setPerson } from "../stores/person";
import { preferences } from "../stores/preferences";
import * as peopleApi from "./api";

/**
 * What the shell knows about who is signed in (32.4): whether this udl has people at all (a hub),
 * and whether the browser is the hub's API key or a person's session. Standalone udl never asks
 * for a person; a hub's account pages say in plain words what a key cannot do.
 */
export type Viewer = "unknown" | "key" | "person";

/** The authorization request id, kept in memory only between leaving and returning from login. */
let pendingAuthorize: string | null = null;

export function rememberAuthorizeRequest(id: string): void {
	pendingAuthorize = id;
}

export function takeAuthorizeRequest(): string | null {
	const id = pendingAuthorize;
	pendingAuthorize = null;
	return id;
}

export function forgetAuthorizeRequest(): void {
	pendingAuthorize = null;
}

/** The sign-in link's secret, kept in memory only between the root's beforeLoad and the page. */
let pendingDeviceLink: string | null = null;

export function rememberDeviceLink(link: string): void {
	pendingDeviceLink = link;
}

export function takeDeviceLink(): string | null {
	const link = pendingDeviceLink;
	pendingDeviceLink = null;
	return link;
}

export function forgetDeviceLink(): void {
	pendingDeviceLink = null;
}

interface PeopleStore {
	available: boolean | null;
	oauthAvailable: boolean | null;
	methodsError: string | null;
	viewer: Viewer;
	identifyError: string | null;
	hubAdmin: boolean;
	/** The areas whose `<area>.read` permission this person has (32.7), from `/auth/account`. */
	reads: readonly string[];
	/** The areas whose `<area>.admin` permission this person has (32.10), from `/auth/account`. */
	manages: readonly string[];
	/** The workspaces this person is a member of, from `/auth/account` (32.10). */
	memberships: readonly string[];
	/** The workspace this person starts in, from `/auth/account` (32.10). */
	defaultWorkspace: string | null;
	/** The news about this person's access, newest first (32.28); null until it has been read. */
	notices: readonly peopleApi.AccessNoticeInfo[] | null;
	/** Why the news couldn't be read the last time, in the server's words. */
	noticesProblem: string | null;
	loadNotices: () => Promise<void>;
	/** Mark the news in `notices` as read, not what came since; how many entries that were. */
	markNoticesSeen: () => Promise<number>;
	loadMethods: () => Promise<boolean>;
	identify: () => Promise<Viewer>;
	resetViewer: () => void;
	resetPeople: () => void;
}

export const usePeople = create<PeopleStore>((set, get) => ({
	available: null,
	oauthAvailable: null,
	methodsError: null,
	viewer: "unknown",
	identifyError: null,
	hubAdmin: false,
	reads: [],
	manages: [],
	memberships: [],
	defaultWorkspace: null,
	notices: null,
	noticesProblem: null,

	loadNotices: async () => {
		if (get().viewer !== "person") {
			return;
		}
		try {
			const notices = await peopleApi.getAccessNotices();
			set({ notices, noticesProblem: null });
		} catch (error) {
			// (What was read before stays; the account page says what went wrong.)
			set({ noticesProblem: peopleApi.said(error) });
		}
	},

	markNoticesSeen: async () => {
		const shown = get().notices ?? [];
		const newest = shown.find((one) => !one.seen);
		if (newest === undefined) {
			return 0;
		}
		const marked = await peopleApi.markAccessNoticesSeen(newest.at);
		await get().loadNotices();
		if (get().noticesProblem !== null) {
			// (The hub has marked them, only the list couldn't be read again.)
			set({ notices: shown.map((one) => ({ ...one, seen: true })) });
		}
		return marked;
	},

	loadMethods: async () => {
		const known = get().available;
		if (known !== null) {
			return known;
		}
		set({ methodsError: null });
		try {
			const methods = await peopleApi.getMethods();
			set({
				available: methods.people,
				oauthAvailable: methods.oauth,
				methodsError: null,
			});
			return methods.people;
		} catch (error) {
			set({ methodsError: peopleApi.said(error) });
			return false;
		}
	},

	identify: async () => {
		const current = get().viewer;
		if (current !== "unknown") {
			return current;
		}
		set({ identifyError: null });
		if (get().available === null) {
			await get().loadMethods();
		}
		const available = get().available;
		if (available === null) {
			set({ identifyError: get().methodsError ?? "udl could not be reached. Try again." });
			return "unknown";
		}
		if (!available) {
			setPerson("key");
			set({
				viewer: "key",
				hubAdmin: false,
				reads: [],
				manages: [],
				memberships: [],
				defaultWorkspace: null,
				notices: null,
				noticesProblem: null,
				identifyError: null,
			});
			return "key";
		}
		try {
			const account = await peopleApi.getAccount();
			setPerson(account.user.handle);
			set({
				viewer: "person",
				hubAdmin: account.user.hub_admin,
				reads: account.reads,
				manages: account.manages,
				memberships: account.memberships.map((membership) => membership.workspace),
				defaultWorkspace: account.user.default_workspace,
				identifyError: null,
			});
			return "person";
		} catch (error) {
			if (error instanceof peopleApi.PeopleError && error.status === 401) {
				setPerson("key");
				set({
					viewer: "key",
					hubAdmin: false,
					reads: [],
					manages: [],
					memberships: [],
					defaultWorkspace: null,
					notices: null,
					noticesProblem: null,
					identifyError: null,
				});
				return "key";
			}
			set({ identifyError: peopleApi.said(error) });
			return "unknown";
		}
	},

	resetViewer: () => {
		setPerson(null);
		set({
			viewer: "unknown",
			hubAdmin: false,
			reads: [],
			manages: [],
			memberships: [],
			defaultWorkspace: null,
			notices: null,
			noticesProblem: null,
			identifyError: null,
		});
	},

	resetPeople: () => {
		pendingAuthorize = null;
		setPerson(null);
		set({
			available: null,
			oauthAvailable: null,
			methodsError: null,
			viewer: "unknown",
			identifyError: null,
			hubAdmin: false,
			reads: [],
			manages: [],
			memberships: [],
			defaultWorkspace: null,
			notices: null,
			noticesProblem: null,
		});
	},
}));

export function resetPeopleForTests(): void {
	usePeople.getState().resetPeople();
	preferences.getState().clear();
}
