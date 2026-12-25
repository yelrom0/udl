/**
 * What the comment box and the chat share when the chat is popped out (66.4): the draft kept
 * for an item, the place a chat is shown, and the small signals that move a chat between the
 * box, the side panel and a window of its own. They are browser storage plus window events, so
 * every view of the same person sees the same thing without a server round trip.
 */

import { useEffect, useState } from "react";

export const DRAFT_PREFIX = "udl-comments-draft:";
export const DRAFT_EVENT = "udl:comments-draft";
export const PLACE_PREFIX = "udl-chat-place:";
export const PLACE_EVENT = "udl:chat-place";
export const RETURN_KEY = "udl-chat-return";
export const RETURN_EVENT = "udl:chat-return";
export const PICK_EVENT = "udl:chat-pick";
export const CURRENT_ABOUT_EVENT = "udl:current-about";

export type ChatPlace = "box" | "panel" | "window";

export interface StoredDraft {
	text: string;
	kind: string;
	reply_to: string | null;
	mentions: string[];
}

function storage(): Storage | null {
	return typeof localStorage === "undefined" ? null : localStorage;
}

function emit(name: string, detail: unknown): void {
	if (typeof window === "undefined") return;
	window.dispatchEvent(new CustomEvent(name, { detail }));
}

export function draftKey(item: string | undefined): string {
	return `${DRAFT_PREFIX}${item ?? "page"}`;
}

export function readDraft(item: string | undefined): StoredDraft | null {
	const raw = storage()?.getItem(draftKey(item)) ?? null;
	if (raw === null) return null;
	try {
		const parsed: unknown = JSON.parse(raw);
		if (typeof parsed !== "object" || parsed === null) return null;
		const record = parsed as Record<string, unknown>;
		return {
			text: typeof record.text === "string" ? record.text : "",
			kind: typeof record.kind === "string" ? record.kind : "progress",
			reply_to: typeof record.reply_to === "string" ? record.reply_to : null,
			mentions: Array.isArray(record.mentions)
				? record.mentions.filter((one): one is string => typeof one === "string")
				: [],
		};
	} catch {
		return null;
	}
}

export function writeDraft(item: string | undefined, draft: StoredDraft): void {
	const store = storage();
	if (store === null) return;
	if (draft.text.trim() === "") {
		store.removeItem(draftKey(item));
	} else {
		store.setItem(draftKey(item), JSON.stringify(draft));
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
	return `${PLACE_PREFIX}${chat}`;
}

export function readPlace(chat: string): ChatPlace | null {
	const raw = storage()?.getItem(placeKey(chat)) ?? null;
	return raw === "box" || raw === "panel" || raw === "window" ? raw : null;
}

export function setPlace(chat: string, place: ChatPlace): void {
	const store = storage();
	if (store === null) return;
	store.setItem(placeKey(chat), place);
	emit(PLACE_EVENT, { chat });
}

export function clearPlace(chat: string): void {
	const store = storage();
	if (store === null) return;
	if (store.getItem(placeKey(chat)) === null) return;
	store.removeItem(placeKey(chat));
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

export function readReturn(): ReturnSignal | null {
	const raw = storage()?.getItem(RETURN_KEY) ?? null;
	if (raw === null) return null;
	try {
		const parsed: unknown = JSON.parse(raw);
		if (typeof parsed !== "object" || parsed === null) return null;
		const record = parsed as Record<string, unknown>;
		if (typeof record.chat !== "string" || typeof record.at !== "number") return null;
		return { chat: record.chat, at: record.at };
	} catch {
		return null;
	}
}

export function sendReturn(chat: string): void {
	const store = storage();
	if (store === null) return;
	const signal: ReturnSignal = { chat, at: Date.now() };
	store.setItem(RETURN_KEY, JSON.stringify(signal));
	emit(RETURN_EVENT, signal);
}

export function subscribeReturn(chat: string, onReturn: () => void): () => void {
	if (typeof window === "undefined") return () => {};
	const onCustom = (event: Event): void => {
		const detail = (event as CustomEvent<ReturnSignal>).detail;
		if (detail?.chat === chat) onReturn();
	};
	const onStorage = (event: StorageEvent): void => {
		if (event.key !== RETURN_KEY && event.key !== null) return;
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

/** Ask the shell's chat panel to show `chat`, in this tab or another one. */
export function showInPanel(chat: string): void {
	const store = storage();
	if (store !== null) store.setItem("udl.orch.chat", chat);
	emit(PICK_EVENT, { chat });
}

export function subscribePick(onPick: (chat: string) => void): () => void {
	if (typeof window === "undefined") return () => {};
	const onCustom = (event: Event): void => {
		const detail = (event as CustomEvent<{ chat?: string }>).detail;
		if (typeof detail?.chat === "string") onPick(detail.chat);
	};
	const onStorage = (event: StorageEvent): void => {
		if (event.key === "udl.orch.chat" && event.newValue !== null) onPick(event.newValue);
	};
	window.addEventListener(PICK_EVENT, onCustom);
	window.addEventListener("storage", onStorage);
	return () => {
		window.removeEventListener(PICK_EVENT, onCustom);
		window.removeEventListener("storage", onStorage);
	};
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
	const store = storage();
	if (store === null) return;
	store.setItem(`udl-comments-chat:${item}`, chat);
}

export function isWindowPath(): boolean {
	return typeof window !== "undefined" && window.location.pathname.startsWith("/ui/panel/");
}
