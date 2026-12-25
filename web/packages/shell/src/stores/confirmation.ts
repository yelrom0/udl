/**
 * "Confirm it's you": a guarded action that answers `confirmation_required` asks for the
 * signed-in person's password (and second factor) or a passkey, then runs again by itself.
 * Requests that wait at the same time share one question; one answer settles them all.
 */

import { useStore } from "zustand";
import { createStore } from "zustand/vanilla";

export interface ConfirmationQuestion {
	readonly reason: string | null;
	readonly waiters: Array<(yes: boolean) => void>;
}

/** A guarded action whose confirmation was cancelled: the page stays as it was. */
export class ConfirmationCancelled extends Error {
	constructor() {
		super("Confirmation cancelled");
		this.name = "ConfirmationCancelled";
	}
}

export const confirmations = createStore<{ asked: readonly ConfirmationQuestion[] }>(() => ({
	asked: [],
}));

/** Ask the signed-in person to confirm it's them; true when they did. */
export function askConfirmation(reason: string | null = null): Promise<boolean> {
	return new Promise((settle) => {
		const [existing] = confirmations.getState().asked;
		if (existing !== undefined) {
			existing.waiters.push(settle);
			return;
		}
		confirmations.setState({ asked: [{ reason, waiters: [settle] }] });
	});
}

/** Answer the confirmation on the page; every waiting request hears the same answer. */
export function answerConfirmation(yes: boolean): void {
	const [first, ...rest] = confirmations.getState().asked;
	if (first === undefined) {
		return;
	}
	confirmations.setState({ asked: rest });
	for (const settle of first.waiters) {
		settle(yes);
	}
}

export const useConfirmation = () => useStore(confirmations, (state) => state.asked[0] ?? null);
