/**
 * Who this tab's data belongs to (45.16): the person's own id, the server's key for a standalone
 * udl, and null when signed out. Plugins keep pages per person with this one small store; the
 * kind of viewer is not enough (two people are both "person").
 */

import { create } from "zustand";

export interface PersonState {
	/** The signed-in person's handle, "key" for the server's own key, null when signed out. */
	id: string | null;
}

export const person = create<PersonState>(() => ({ id: null }));

/** Remember whose data this tab holds; a change empties what plugins kept for the last one. */
export function setPerson(id: string | null): void {
	if (person.getState().id !== id) {
		person.setState({ id });
	}
}
