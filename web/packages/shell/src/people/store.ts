import { create } from "zustand";
import * as peopleApi from "./api";

/**
 * What the shell knows about who is signed in (32.4): whether this udl has people at all (a hub),
 * and whether the browser is the hub's API key or a person's session. Standalone udl never asks
 * for a person; a hub's account pages say in plain words what a key cannot do.
 */
export type Viewer = "unknown" | "key" | "person";

interface PeopleStore {
	available: boolean | null;
	viewer: Viewer;
	hubAdmin: boolean;
	loadMethods: () => Promise<boolean>;
	identify: () => Promise<Viewer>;
	setPerson: (hubAdmin: boolean) => void;
	resetViewer: () => void;
	resetPeople: () => void;
}

export const usePeople = create<PeopleStore>((set, get) => ({
	available: null,
	viewer: "unknown",
	hubAdmin: false,

	loadMethods: async () => {
		const known = get().available;
		if (known !== null) {
			return known;
		}
		try {
			const answer = await fetch("/auth/methods", { credentials: "same-origin" });
			if (!answer.ok) {
				set({ available: false });
				return false;
			}
			const body: unknown = await answer.json();
			const people =
				typeof body === "object" &&
				body !== null &&
				"people" in body &&
				typeof (body as { people?: unknown }).people === "boolean"
					? (body as { people: boolean }).people
					: false;
			set({ available: people });
			return people;
		} catch {
			set({ available: false });
			return false;
		}
	},

	identify: async () => {
		const current = get().viewer;
		if (current !== "unknown") {
			return current;
		}
		const available = get().available ?? (await get().loadMethods());
		if (!available) {
			set({ viewer: "key", hubAdmin: false });
			return "key";
		}
		try {
			const account = await peopleApi.getAccount();
			set({ viewer: "person", hubAdmin: account.user.hub_admin });
			return "person";
		} catch (error) {
			if (error instanceof peopleApi.PeopleError && error.status === 401) {
				set({ viewer: "key", hubAdmin: false });
				return "key";
			}
			throw error;
		}
	},

	setPerson: (hubAdmin: boolean) => {
		set({ viewer: "person", hubAdmin });
	},

	resetViewer: () => {
		set({ viewer: "unknown", hubAdmin: false });
	},

	resetPeople: () => {
		set({ available: null, viewer: "unknown", hubAdmin: false });
	},
}));

export function resetPeopleForTests(): void {
	usePeople.getState().resetPeople();
}
