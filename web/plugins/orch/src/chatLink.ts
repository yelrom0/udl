/**
 * What the comment box and the chat share when the chat is popped out (66.4): the draft kept
 * for an item, the place a chat is shown, and the small signals that move a chat between the
 * box, the side panel and a window of its own. They are browser storage plus window events, so
 * every view of the same person sees the same thing without a server round trip.
 */

import { useEffect, useState } from "react";
import { count, objectOrNull, onlyTexts, shape, stored, text, textOr, textOrNull } from "./read";
import { basePath, scopedKey } from "./workspace";

export const DRAFT_PREFIX = "udl-comments-draft:";
export const DRAFT_EVENT = "udl:comments-draft";
export const PLACE_PREFIX = "udl-chat-place:";
export const PLACE_EVENT = "udl:chat-place";
export const RETURN_KEY = "udl-chat-return";
export const RETURN_EVENT = "udl:chat-return";
export const PICK_EVENT = "udl:chat-pick";
export const OPEN_EVENT = "udl:chat-open";
export const CURRENT_ABOUT_EVENT = "udl:current-about";

export type ChatPlace = "box" | "panel" | "window";

export interface StoredDraft {
	text: string;
	kind: string;
	reply_to: string | null;
	mentions: string[];
}

function storage(): Storage | null {
	try {
		return typeof localStorage === "undefined" ? null : localStorage;
	} catch {
		return null;
	}
}

function readItem(key: string): string | null {
	const store = storage();
	if (store === null) return null;
	try {
		return store.getItem(key);
	} catch {
		return null;
	}
}

function writeItem(key: string, value: string): void {
	const store = storage();
	if (store === null) return;
	try {
		store.setItem(key, value);
	} catch {
		// (Private mode, or a full store: the value lasts this visit.)
	}
}

function removeItem(key: string): void {
	const store = storage();
	if (store === null) return;
	try {
		store.removeItem(key);
	} catch {
		// (Private mode, or a full store: nothing to remove.)
	}
}

function emit(name: string, detail: unknown): void {
	if (typeof window === "undefined") return;
	window.dispatchEvent(new CustomEvent(name, { detail }));
}

export function draftKey(item: string | undefined): string {
	return scopedKey(`${DRAFT_PREFIX}${item ?? "page"}`);
}

const Draft = objectOrNull(
	shape({ text, kind: textOr("progress"), reply_to: textOrNull, mentions: onlyTexts }),
);

export function readDraft(item: string | undefined): StoredDraft | null {
	return stored(readItem(draftKey(item)), Draft);
}

export function writeDraft(item: string | undefined, draft: StoredDraft): void {
	if (draft.text.trim() === "") {
		removeItem(draftKey(item));
	} else {
		writeItem(draftKey(item), JSON.stringify(draft));
	}
	emit(DRAFT_EVENT, { item: item ?? "page" });
}

function mentionsIn(text: string): string[] {
	const found: string[] = [];
	for (const match of text.matchAll(/@([A-Za-z0-9._-]+)/g)) {
		const name = match[1] ?? "";
		if (name !== "") found.push(name.replace(/[.-]+$/, ""));
	}
	return found;
}

/**
 * Put `text` into the draft kept for `item` (`insert` adds a line, `replace` replaces the text)
 * and say so. The box updates from the draft, or picks it up when the page is next opened.
 */
export function putInComment(
	item: string | undefined,
	text: string,
	mode: "insert" | "replace" = "insert",
): StoredDraft {
	const existing = readDraft(item);
	const current = existing?.text ?? "";
	const joined =
		mode === "replace" || current === "" || /\s$/.test(current)
			? mode === "replace"
				? text
				: `${current}${text}`
			: `${current}\n${text}`;
	const mentions = [...new Set([...(existing?.mentions ?? []), ...mentionsIn(text)])];
	const next: StoredDraft = {
		text: joined,
		kind: existing?.kind ?? "progress",
		reply_to: existing?.reply_to ?? null,
		mentions,
	};
	writeDraft(item, next);
	return next;
}

export function subscribeDraft(item: string | undefined, onChange: () => void): () => void {
	if (typeof window === "undefined") return () => {};
	const key = draftKey(item);
	const onCustom = (event: Event): void => {
		const detail = (event as CustomEvent<{ item?: string }>).detail;
		if (detail?.item === undefined || detail.item === (item ?? "page")) onChange();
	};
	const onStorage = (event: StorageEvent): void => {
		if (event.key === null || event.key === key) onChange();
	};
	window.addEventListener(DRAFT_EVENT, onCustom);
	window.addEventListener("storage", onStorage);
	return () => {
		window.removeEventListener(DRAFT_EVENT, onCustom);
		window.removeEventListener("storage", onStorage);
	};
}

export function placeKey(chat: string): string {
	return scopedKey(`${PLACE_PREFIX}${chat}`);
}

export function readPlace(chat: string): ChatPlace | null {
	const raw = readItem(placeKey(chat));
	return raw === "box" || raw === "panel" || raw === "window" ? raw : null;
}

export function setPlace(chat: string, place: ChatPlace): void {
	writeItem(placeKey(chat), place);
	emit(PLACE_EVENT, { chat });
}

export function clearPlace(chat: string): void {
	if (readItem(placeKey(chat)) === null) return;
	removeItem(placeKey(chat));
	emit(PLACE_EVENT, { chat });
}

export function subscribePlace(chat: string, onChange: () => void): () => void {
	if (typeof window === "undefined") return () => {};
	const key = placeKey(chat);
	const onCustom = (event: Event): void => {
		const detail = (event as CustomEvent<{ chat?: string }>).detail;
		if (detail?.chat === undefined || detail.chat === chat) onChange();
	};
	const onStorage = (event: StorageEvent): void => {
		if (event.key === null || event.key === key) onChange();
	};
	window.addEventListener(PLACE_EVENT, onCustom);
	window.addEventListener("storage", onStorage);
	return () => {
		window.removeEventListener(PLACE_EVENT, onCustom);
		window.removeEventListener("storage", onStorage);
	};
}

/** The place a chat is in now, updated when it moves. */
export function useChatPlace(chat: string): ChatPlace | null {
	const [place, set] = useState<ChatPlace | null>(() => (chat === "" ? null : readPlace(chat)));
	useEffect(() => {
		if (chat === "") {
			set(null);
			return;
		}
		set(readPlace(chat));
		return subscribePlace(chat, () => set(readPlace(chat)));
	}, [chat]);
	return place;
}

export interface ReturnSignal {
	chat: string;
	at: number;
}

function returnKey(): string {
	return scopedKey(RETURN_KEY);
}

const Return = shape({ chat: textOrNull, at: count });

export function readReturn(): ReturnSignal | null {
	const signal = stored(readItem(returnKey()), Return);
	if (signal === null || signal.chat === null || signal.at === null) return null;
	return { chat: signal.chat, at: signal.at };
}

export function sendReturn(chat: string): void {
	const signal: ReturnSignal = { chat, at: Date.now() };
	writeItem(returnKey(), JSON.stringify(signal));
	emit(RETURN_EVENT, signal);
}

export function subscribeReturn(chat: string, onReturn: () => void): () => void {
	if (typeof window === "undefined") return () => {};
	const onCustom = (event: Event): void => {
		const detail = (event as CustomEvent<ReturnSignal>).detail;
		if (detail?.chat === chat) onReturn();
	};
	const onStorage = (event: StorageEvent): void => {
		if (event.key !== returnKey() && event.key !== null) return;
		const signal = readReturn();
		if (signal?.chat === chat) onReturn();
	};
	window.addEventListener(RETURN_EVENT, onCustom);
	window.addEventListener("storage", onStorage);
	return () => {
		window.removeEventListener(RETURN_EVENT, onCustom);
		window.removeEventListener("storage", onStorage);
	};
}

/** Remember which chat the shell's panel window should open (this browser only). */
export function rememberPanelChat(chat: string): void {
	writeItem(scopedKey("udl.orch.chat"), chat);
}

/** Ask the shell's chat panel to show `chat` in this tab, and remember it for a window. */
export function showInPanel(chat: string): void {
	rememberPanelChat(chat);
	emit(PICK_EVENT, { chat });
}

export function subscribePick(onPick: (chat: string) => void): () => void {
	if (typeof window === "undefined") return () => {};
	const onCustom = (event: Event): void => {
		const detail = (event as CustomEvent<{ chat?: string }>).detail;
		if (typeof detail?.chat === "string") onPick(detail.chat);
	};
	window.addEventListener(PICK_EVENT, onCustom);
	return () => {
		window.removeEventListener(PICK_EVENT, onCustom);
	};
}

/** Ask this page to open `chat` in its side panel (45.57: a notification was clicked). */
export function openChat(chat: string): void {
	emit(OPEN_EVENT, { chat });
}

export function subscribeOpenChat(onOpen: (chat: string) => void): () => void {
	const onCustom = (event: Event): void => {
		const detail = (event as CustomEvent<{ chat?: string }>).detail;
		if (typeof detail?.chat === "string") onOpen(detail.chat);
	};
	window.addEventListener(OPEN_EVENT, onCustom);
	return () => {
		window.removeEventListener(OPEN_EVENT, onCustom);
	};
}

const CHAT_HASH = /^#chat-([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$/;

/** The end of an address that opens `chat` on the page it leads to. */
export function chatHash(chat: string): string {
	return `#chat-${chat}`;
}

/** The chat this page's address names, when it names one. The name goes from the address, so a
 * reload doesn't open the chat again. */
export function takeChatFromAddress(): string | null {
	const chat = CHAT_HASH.exec(window.location.hash)?.[1];
	if (chat === undefined) {
		return null;
	}
	const { pathname, search } = window.location;
	window.history.replaceState(window.history.state, "", `${pathname}${search}`);
	return chat;
}

export interface AboutRef {
	readonly kind: "task" | "feature" | "question";
	readonly label: string;
	readonly project: string;
}

/** What a chat's `about` item says: `task:udl:26.1` is the task 26.1 of project udl. */
export function parseAbout(item: string): AboutRef | null {
	const parts = item.split(":");
	const kind = parts[0];
	if (kind !== "task" && kind !== "feature" && kind !== "question") return null;
	const label = parts[parts.length - 1] ?? "";
	if (label === "" || parts.length < 2) return null;
	const project = parts.length >= 3 ? parts.slice(1, -1).join(":") : "";
	return { kind, label, project };
}

/** A readable name for an item: `task 26.1` rather than `task:udl:26.1`. */
export function aboutLabel(item: string): string {
	const ref = parseAbout(item);
	return ref === null ? item : `${ref.kind} ${ref.label}`;
}

let currentAboutItem: string | null = null;

/** The item whose page is open here, so a chat can be attached to it ("Talk about this task"). */
export function setCurrentAbout(item: string | null): void {
	if (currentAboutItem === item) return;
	currentAboutItem = item;
	emit(CURRENT_ABOUT_EVENT, { item });
}

export function useCurrentAbout(): string | null {
	const [item, set] = useState<string | null>(currentAboutItem);
	useEffect(() => {
		set(currentAboutItem);
		const onCustom = (): void => {
			set(currentAboutItem);
		};
		window.addEventListener(CURRENT_ABOUT_EVENT, onCustom);
		return () => {
			window.removeEventListener(CURRENT_ABOUT_EVENT, onCustom);
		};
	}, []);
	return item;
}

/** The chat id and item label from what a chat's `about` says. */
export function aboutItem(about: unknown): string {
	if (typeof about !== "object" || about === null) return "";
	const item = (about as { item?: unknown }).item;
	return typeof item === "string" ? item : "";
}

/** Remember which chat the comment box of `item` was showing (what its own storage keeps). */
export function rememberCommentChat(item: string, chat: string): void {
	writeItem(scopedKey(`udl-comments-chat:${item}`), chat);
}

export function isWindowPath(): boolean {
	return (
		typeof window !== "undefined" && window.location.pathname.startsWith(`${basePath()}/panel/`)
	);
}
