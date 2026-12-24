/**
 * "Confirm it's you": a guarded action that answers `confirmation_required` asks for the
 * signed-in person's password (and second factor) or a passkey, then runs again by itself.
 */

import { useStore } from "zustand";
import { createStore } from "zustand/vanilla";

export interface ConfirmationQuestion {
	readonly reason: string | null;
	readonly settle: (yes: boolean) => void;
}

export const confirmations = createStore<{ asked: readonly ConfirmationQuestion[] }>(() => ({
	asked: [],
}));

let pendingReason: string | null = null;

/** Say why the next confirmation is asked (for example, that it signs this browser out). */
export function setConfirmationReason(reason: string | null): void {
	pendingReason = reason;
}

/** Ask the signed-in person to confirm it's them; true when they did. */
export function askConfirmation(reason: string | null = pendingReason): Promise<boolean> {
	pendingReason = null;
	return new Promise((settle) => {
		confirmations.setState(({ asked }) => ({
			asked: [...asked, { reason, settle }],
		}));
	});
}

/** Answer the confirmation on the page. */
export function answerConfirmation(yes: boolean): void {
	const [first, ...rest] = confirmations.getState().asked;
	if (first === undefined) {
		return;
	}
	confirmations.setState({ asked: rest });
	first.settle(yes);
}

export const useConfirmation = () =>
	useStore(confirmations, (state) => state.asked[0] ?? null);
