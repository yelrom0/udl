/**
 * How a person types in udl's text boxes (45.47): Normal, or with Vim's or Emacs' keys.
 *
 * The shell knows the person's choice and says it on the page's root element. The shell and each
 * plugin have their own copy of this module, so the page is the one place they all can read.
 */

import { useSyncExternalStore } from "react";

export type Typing = "normal" | "vim" | "emacs";

const ATTRIBUTE = "data-typing";

/** The mode a stored preference names; anything else is Normal. */
export function typingOf(value: unknown): Typing {
	const mode = typeof value === "object" && value !== null && "mode" in value ? value.mode : null;
	return mode === "vim" || mode === "emacs" ? mode : "normal";
}

/** Say on the page how this person types. Only the shell does. */
export function setTyping(mode: Typing): void {
	if (mode === "normal") {
		document.documentElement.removeAttribute(ATTRIBUTE);
	} else {
		document.documentElement.setAttribute(ATTRIBUTE, mode);
	}
}

const TOUCH = "(hover: none) and (pointer: coarse)";

/** Whether this device is made for a keyboard: a phone has no Escape key to leave a mode with. */
export function hasKeyboard(): boolean {
	return typeof matchMedia !== "function" || !matchMedia(TOUCH).matches;
}

function subscribe(listener: () => void): () => void {
	const watch = new MutationObserver(listener);
	watch.observe(document.documentElement, { attributeFilter: [ATTRIBUTE] });
	return () => watch.disconnect();
}

function snapshot(): Typing {
	return hasKeyboard()
		? typingOf({ mode: document.documentElement.getAttribute(ATTRIBUTE) })
		: "normal";
}

/** How this person types here, now: open pages follow a change at once. */
export function useTyping(): Typing {
	return useSyncExternalStore(subscribe, snapshot, snapshot);
}
