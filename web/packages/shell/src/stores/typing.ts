/**
 * How the signed-in person types (45.47): their preference `typing`, put on the page where every
 * text box reads it, the plugins' too. Another tab of the same browser hears of a new choice at
 * once; another computer reads it with the other preferences.
 */

import { setTyping, type Typing, typingOf } from "@udl/ui";
import { preferences } from "./preferences";

const KEY = "typing";

/** What the tabs of one browser tell each other: the choice that udl has just kept. */
const tabs = new BroadcastChannel("udl.typing");

/** The choice, as a stored preference: Normal is none. */
function withMode(
	values: Record<string, Record<string, unknown>>,
	mode: Typing,
): Record<string, Record<string, unknown>> {
	const { [KEY]: _, ...rest } = values;
	return mode === "normal" ? rest : { ...rest, [KEY]: { mode } };
}

/** Keep the page's typing mode the same as the person's (called when the shell starts). */
export function followTyping(): () => void {
	const show = (): void => setTyping(typingOf(preferences.getState().values[KEY]));
	const heard = (event: MessageEvent<unknown>): void => {
		// (A page that is signed out has nobody's preferences.)
		if (preferences.getState().loaded) {
			preferences.setState(({ values }) => ({ values: withMode(values, typingOf(event.data)) }));
		}
	};
	show();
	const unsubscribe = preferences.subscribe(show);
	tabs.addEventListener("message", heard);
	return () => {
		unsubscribe();
		tabs.removeEventListener("message", heard);
	};
}

/** Choose how this person types, and keep it in udl. */
export async function chooseTyping(mode: Typing): Promise<void> {
	const { set, forget } = preferences.getState();
	const kept = await (mode === "normal" ? forget(KEY) : set(KEY, { mode }));
	if (kept) {
		tabs.postMessage({ mode });
	}
}
