import type { JsonValue, UIContext } from "@udl/ui-sdk";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { completed, completing, matching } from "../chat/keys";
import { aboutLabel, subscribeDraft } from "../chatLink";
import { useKeys } from "../hooks";
import { asArray, asObject, asText, messageOf } from "../json";
import { Markdown } from "../markdown";
import type { Mentionable, MentionRun, Note } from "../model";
import { Section } from "../sections";
import { scopedKey } from "../workspace";
import { CommentChat } from "./commentChat";

const KINDS: readonly string[] = ["progress", "decision", "finding", "review"];

/** What `@` offers in the comment box: the models this person can use here, and the keys of
 * the project's tasks, features and questions (as the chat completes them). */
export interface MentionSource {
	readonly models: readonly Mentionable[];
	readonly keys: readonly string[];
	readonly renewing?: boolean;
}

const MODELS_CACHE = "udl-comment-models:";

function modelsCacheKey(project: string): string {
	return scopedKey(`${MODELS_CACHE}${project}`);
}

function cachedModelNames(project: string): readonly string[] | null {
	try {
		const raw = localStorage.getItem(modelsCacheKey(project));
		if (raw === null) return null;
		const names: unknown = JSON.parse(raw);
		return Array.isArray(names) && names.every((one) => typeof one === "string")
			? (names as readonly string[])
			: null;
	} catch {
		return null;
	}
}

function rememberModelNames(project: string, models: readonly Mentionable[]): void {
	try {
		localStorage.setItem(modelsCacheKey(project), JSON.stringify(models.map((one) => one.name)));
	} catch {
		// (Private mode: no cache.)
	}
}

function forgetModelCaches(): void {
	try {
		for (const key of Object.keys(localStorage)) {
			if (key.startsWith(MODELS_CACHE)) localStorage.removeItem(key);
		}
	} catch {
		// (Private mode: nothing to forget.)
	}
}

function personId(value: unknown): string | null {
	if (typeof value !== "object" || value === null || !("id" in value)) return null;
	const id = (value as { readonly id?: unknown }).id;
	return typeof id === "string" ? id : null;
}

export interface CommentDraft {
	readonly note_kind: string;
	readonly text: string;
	readonly reply_to?: string | null;
	readonly mentions?: string[];
}

export interface CommentsProps {
	readonly notes: readonly Note[];
	/** Add one; given nothing, the list is read-only. */
	readonly onAdd?: ((note: CommentDraft) => Promise<void>) | undefined;
	/** What `@` offers, read when the picker first opens. */
	readonly source?: (() => Promise<MentionSource>) | undefined;
	readonly id?: string | undefined;
	readonly page?: string | undefined;
	/** Which item this box is on: its draft is kept under it until sent. */
	readonly item?: string | undefined;
	/** Stop a mention's answer (66.2). */
	readonly onStopMention?: ((run: string) => Promise<void>) | undefined;
	/** Try a failed or stopped mention again (66.2). */
	readonly onRetryMention?: ((run: string) => Promise<void>) | undefined;
	/** The page's context: when given, the box has its own chat (66.3). */
	readonly ctx?: UIContext | undefined;
	/** The project the item belongs to (for the chat's model list). */
	readonly project?: string | undefined;
	/** The item's own text, for "Ask about this" (the page already has it). */
	readonly spec?: string | undefined;
}

/** The answer of `orch_list_mentionable`, read as models for the picker. */
export function mentionablesOf(value: JsonValue): readonly Mentionable[] {
	return asArray(asObject(value).models).map((raw) => {
		const one = asObject(raw);
		const runner = asText(one.runner);
		const provider = asText(one.provider);
		const host = asText(one.host);
		return {
			name: asText(one.name),
			kind: asText(one.kind, "model"),
			runner: runner === "" ? null : runner,
			provider: provider === "" ? null : provider,
			host: host === "" ? null : host,
			model: asText(one.model),
			costs_money: typeof one.costs_money === "boolean" ? one.costs_money : null,
		};
	});
}

/** The source `@` reads on a page of the orch plugin: the models this person can use here, and
 * the project's tasks, features and questions (as the chat's composer completes them). */
export function useCommentSource(ctx: UIContext, project: string): () => Promise<MentionSource> {
	const keys = useKeys(ctx);
	return useCallback(async () => {
		const listed = await ctx.call("orch_list_mentionable", { project });
		return {
			models: mentionablesOf(listed),
			keys,
			renewing: asObject(listed).renewing === true,
		};
	}, [ctx, project, keys]);
}

/** When a note was written, in the reader's own clock. */
function atOf(at: string): string {
	const when = new Date(at);
	return Number.isNaN(when.getTime()) ? at : when.toLocaleString();
}

function draftKey(item: string | undefined): string {
	return scopedKey(`udl-comments-draft:${item ?? "page"}`);
}

function joinDraft(first: string, second: string): { text: string; added: number } {
	if (first === "" || second === "" || /\s$/.test(first)) {
		return { text: `${first}${second}`, added: first.length };
	}
	return { text: `${first}\n${second}`, added: first.length + 1 };
}

function draftSnapshot(
	text: string,
	kind: string,
	replyTo: string | null,
	picked: readonly Mentionable[],
): string {
	return JSON.stringify({
		text,
		kind,
		reply_to: replyTo,
		mentions: picked.filter((one) => hasMention(text, one.name)).map((one) => one.name),
	});
}

function mentionFromName(name: string): Mentionable {
	return {
		name,
		kind: "model",
		runner: null,
		provider: null,
		host: null,
		model: name,
		costs_money: null,
	};
}

/** Whether `index` in `text` is outside the name: a `.` or `-` belongs to it only when a letter
 * or digit follows (`gpt-5` in `gpt-5.1` is not found, but `@sonnet.` ends the name). */
function outsideName(text: string, index: number): boolean {
	const ch = text[index];
	if (ch === undefined) return true;
	if (ch === "." || ch === "-") return !/[A-Za-z0-9]/.test(text[index + 1] ?? "");
	return !/[A-Za-z0-9_@]/.test(ch);
}

/** Where `@name` is written in the text, with a boundary so `sonnet` is not found in `sonnet-5`. */
function mentionSpans(
	text: string,
	name: string,
): Array<{ readonly start: number; readonly end: number }> {
	const needle = `@${name}`;
	const spans: Array<{ readonly start: number; readonly end: number }> = [];
	let from = 0;
	while (from <= text.length) {
		const at = text.indexOf(needle, from);
		if (at < 0) break;
		if ((at === 0 || outsideName(text, at - 1)) && outsideName(text, at + needle.length)) {
			spans.push({ start: at, end: at + needle.length });
		}
		from = at + 1;
	}
	return spans;
}

function hasMention(text: string, name: string): boolean {
	return mentionSpans(text, name).length > 0;
}

interface RemovedMention {
	readonly one: Mentionable;
	readonly chunks: readonly { readonly at: number; readonly text: string }[];
}

/** Take every `@name` out of the text, each with one of the spaces beside it. */
function withoutMention(
	text: string,
	name: string,
): {
	readonly text: string;
	readonly chunks: readonly { readonly at: number; readonly text: string }[];
} {
	const spans = mentionSpans(text, name);
	if (spans.length === 0) return { text, chunks: [] };
	let result = "";
	let cursor = 0;
	const chunks: Array<{ readonly at: number; readonly text: string }> = [];
	for (const span of spans) {
		if (span.start < cursor) continue;
		let start = span.start;
		let end = span.end;
		if (text[end] === " ") end += 1;
		else if (start > 0 && text[start - 1] === " ") start -= 1;
		result += text.slice(cursor, start);
		chunks.push({ at: result.length, text: text.slice(start, end) });
		cursor = end;
	}
	result += text.slice(cursor);
	return { text: result, chunks };
}

interface LoadedDraft {
	readonly text: string;
	readonly kind: string;
	readonly replyTo: string | null;
	readonly mentions: readonly Mentionable[];
}

function replyLabel(author: string, text: string): string {
	if (text.length <= 60) return `Reply to ${author}: ${text}`;
	const first = text.slice(0, 60);
	const cut = first.lastIndexOf(" ");
	return `Reply to ${author}: ${cut > 0 ? first.slice(0, cut) : first}`;
}

function loadDraft(item: string | undefined): LoadedDraft | null {
	if (typeof localStorage === "undefined") return null;
	const raw = localStorage.getItem(draftKey(item));
	if (raw === null) return null;
	try {
		const parsed: unknown = JSON.parse(raw);
		if (typeof parsed !== "object" || parsed === null) return null;
		const record = parsed as Record<string, unknown>;
		const text = typeof record.text === "string" ? record.text : "";
		const kind =
			typeof record.kind === "string" && KINDS.includes(record.kind) ? record.kind : "progress";
		const replyTo = typeof record.reply_to === "string" ? record.reply_to : null;
		const mentions = Array.isArray(record.mentions)
			? record.mentions.filter((one): one is string => typeof one === "string").map(mentionFromName)
			: [];
		return { text, kind, replyTo, mentions };
	} catch {
		return null;
	}
}

/**
 * The one comment box (66.1): threads one level deep, Reply, the kind, and a composer where `@`
 * offers the models in a group of their own and then tasks, features and questions as in the
 * chat (`chat/keys.ts`). A picked model is a chip; removing the chip takes the mention away. A
 * draft is kept per item in this browser until it is sent. It knows nothing of `orch`'s pages:
 * `notes`, `onAdd` and a source for `@` are all it is given.
 */
export function Comments({
	page,
	notes,
	onAdd,
	source,
	id,
	item,
	onStopMention,
	onRetryMention,
	ctx,
	project,
	spec,
}: CommentsProps) {
	const [initial] = useState(() => loadDraft(item));
	const emptySnapshot = draftSnapshot("", "progress", null, []);
	const stored = useRef<string>(
		initial === null
			? emptySnapshot
			: draftSnapshot(initial.text, initial.kind, initial.replyTo, initial.mentions),
	);
	const [kind, setKind] = useState(initial?.kind ?? "progress");
	const [text, setText] = useState(initial?.text ?? "");
	const [caret, setCaret] = useState(0);
	const [replyTo, setReplyTo] = useState<string | null>(initial?.replyTo ?? null);
	const [picked, setPicked] = useState<readonly Mentionable[]>(initial?.mentions ?? []);
	const mentions = useMemo(
		() => picked.filter((one) => hasMention(text, one.name)),
		[picked, text],
	);
	const [loadedItem, setLoadedItem] = useState(item);
	const [removed, setRemoved] = useState<RemovedMention | null>(null);
	const [offered, setOffered] = useState<MentionSource | null>(null);
	const [picking, setPicking] = useState(false);
	const [busy, setBusy] = useState(false);
	const [busyRun, setBusyRun] = useState<string | null>(null);
	const [error, setError] = useState<string | null>(null);
	const [chatOpen, setChatOpen] = useState(false);
	const [quote, setQuote] = useState("");
	const [selected, setSelected] = useState("");
	const [selectedPos, setSelectedPos] = useState({ x: 16, y: 16 });
	const [replaceUndo, setReplaceUndo] = useState<{
		readonly text: string;
		readonly picked: readonly Mentionable[];
		readonly replyTo: string | null;
	} | null>(null);
	const box = useRef<HTMLTextAreaElement>(null);
	const backFrame = useRef<number | null>(null);
	const currentItem = useRef(item);
	currentItem.current = item;
	const markedAnswers = useRef<string | null>(null);
	useEffect(() => {
		if (ctx === undefined || item === undefined) {
			return;
		}
		const parts = item.split(":");
		if (parts.length !== 3) {
			return;
		}
		const answered = notes
			.flatMap((note) => note.runs ?? [])
			.filter((run) => run.state === "answered")
			.map((run) => run.id);
		if (answered.length === 0) {
			return;
		}
		const signature = answered.join(",");
		if (markedAnswers.current === signature) {
			return;
		}
		markedAnswers.current = signature;
		const [ownerKind, ownerProject, owner] = parts;
		if (ownerKind === undefined || ownerProject === undefined || owner === undefined) {
			return;
		}
		void ctx
			.call("orch_mark_answers_seen", {
				owner_kind: ownerKind,
				owner,
				project: ownerProject,
			})
			.catch(() => undefined);
	}, [ctx, item, notes]);
	const currentText = useRef(text);
	currentText.current = text;
	const currentCaret = useRef(caret);
	currentCaret.current = caret;
	const open = useRef(true);
	useEffect(() => {
		open.current = true;
		return () => {
			open.current = false;
		};
	}, []);
	const cancelBack = (): void => {
		if (backFrame.current !== null) {
			cancelAnimationFrame(backFrame.current);
			backFrame.current = null;
		}
	};
	const back = (at: number): void => {
		cancelBack();
		backFrame.current = requestAnimationFrame(() => {
			backFrame.current = null;
			box.current?.focus();
			box.current?.setSelectionRange(at, at);
		});
	};
	useEffect(
		() => () => {
			if (backFrame.current !== null) cancelAnimationFrame(backFrame.current);
		},
		[],
	);

	const applyDraft = useCallback(
		(draft: LoadedDraft | null): void => {
			const nextKind = draft?.kind ?? "progress";
			const nextText = draft?.text ?? "";
			const nextReply = draft?.replyTo ?? null;
			const nextPicked = draft?.mentions ?? [];
			stored.current =
				draft === null ? emptySnapshot : draftSnapshot(nextText, nextKind, nextReply, nextPicked);
			setKind(nextKind);
			setText(nextText);
			setReplyTo(nextReply);
			setPicked(nextPicked);
			setRemoved(null);
			setError(null);
		},
		[emptySnapshot],
	);

	useEffect(() => {
		if (loadedItem === item) return;
		applyDraft(loadDraft(item));
		setChatOpen(false);
		setQuote("");
		setSelected("");
		setReplaceUndo(null);
		setLoadedItem(item);
	}, [item, loadedItem, applyDraft]);

	useEffect(() => {
		if (ctx === undefined) return;
		const onUp = (): void => {
			if (typeof window === "undefined") return;
			const selection = window.getSelection();
			const chosenText = selection?.toString().trim() ?? "";
			const inThread = notes.some((one) => one.text.includes(chosenText));
			if (chosenText === "" || (!inThread && !(spec ?? "").includes(chosenText))) {
				setSelected("");
				return;
			}
			let position = { x: 16, y: 16 };
			try {
				const rect = selection?.getRangeAt(0).getBoundingClientRect();
				if (rect !== undefined) {
					const left = Math.max(4, Math.min(rect.left, window.innerWidth - 140));
					position = { x: left, y: rect.bottom + 4 };
				}
			} catch {
				// (A selection without a range keeps a readable place for the button.)
			}
			setSelected(chosenText);
			setSelectedPos(position);
		};
		document.addEventListener("mouseup", onUp);
		document.addEventListener("keyup", onUp);
		return () => {
			document.removeEventListener("mouseup", onUp);
			document.removeEventListener("keyup", onUp);
		};
	}, [ctx, notes, spec]);

	useEffect(
		() =>
			subscribeDraft(item, () => {
				applyDraft(loadDraft(item));
			}),
		[item, applyDraft],
	);

	useEffect(() => {
		if (loadedItem !== item || typeof localStorage === "undefined") return;
		const snapshot = draftSnapshot(text, kind, replyTo, picked);
		if (stored.current === snapshot) return;
		const key = draftKey(item);
		if (text.trim() === "") {
			localStorage.removeItem(key);
			stored.current = emptySnapshot;
			return;
		}
		localStorage.setItem(
			key,
			JSON.stringify({
				text,
				kind,
				reply_to: replyTo,
				mentions: mentions.map((one) => one.name),
			}),
		);
		stored.current = snapshot;
	}, [loadedItem, item, text, kind, replyTo, mentions, picked, emptySnapshot]);

	const rootOf = useCallback(
		(note: Note): Note => {
			let current = note;
			const seen = new Set<string>();
			while (current.reply_to != null && !seen.has(current.reply_to)) {
				seen.add(current.reply_to);
				const parent = notes.find((one) => one.id === current.reply_to);
				if (parent === undefined) break;
				current = parent;
			}
			return current;
		},
		[notes],
	);
	const top = useMemo(
		() => notes.filter((one) => one.reply_to == null || rootOf(one) === one),
		[notes, rootOf],
	);
	const replyingTo = useMemo(
		() => notes.find((one) => one.id === replyTo) ?? null,
		[notes, replyTo],
	);
	const found = completing(text, caret);
	const asking = picking && found !== null && found.kind === "@" ? found : null;
	const isAsking = asking !== null;

	useEffect(() => {
		if (ctx === undefined) return;
		const person = ctx.stores.person;
		if (person === undefined) return;
		let was = personId(person.getState());
		return person.subscribe((next) => {
			const now = personId(next);
			if (now !== was) {
				was = now;
				forgetModelCaches();
			}
		});
	}, [ctx]);

	useEffect(() => {
		if (!isAsking || source === undefined) return;
		const cached = project === undefined ? null : cachedModelNames(project);
		if (cached !== null) {
			setOffered((old) => (old !== null ? old : { models: cached.map(mentionFromName), keys: [] }));
		}
		let stopped = false;
		let timer: ReturnType<typeof setTimeout> | undefined;
		const readAgain = async (): Promise<void> => {
			try {
				const read = await source();
				if (stopped) return;
				setOffered(read);
				if (project !== undefined) rememberModelNames(project, read.models);
				if (read.renewing === true) {
					timer = setTimeout(() => {
						void (async () => {
							try {
								const again = await source();
								if (stopped) return;
								setOffered(again);
								if (project !== undefined) rememberModelNames(project, again.models);
							} catch (failure) {
								if (!stopped) setError(messageOf(failure));
							}
						})();
					}, 3000);
				}
			} catch (failure) {
				if (!stopped) setError(messageOf(failure));
			}
		};
		void readAgain();
		return () => {
			stopped = true;
			if (timer !== undefined) clearTimeout(timer);
		};
	}, [isAsking, source, project]);

	const modelNames = useMemo(() => (offered?.models ?? []).map((one) => one.name), [offered]);
	const shownModels = useMemo(() => {
		if (asking === null || offered === null) return [];
		const names = new Set(matching(asking.token, modelNames));
		return offered.models.filter((one) => names.has(one.name));
	}, [asking, offered, modelNames]);
	const shownKeys = useMemo(() => {
		if (asking === null || offered === null) return [];
		return matching(asking.token, offered.keys);
	}, [asking, offered]);

	const change = (value: string, next: number): void => {
		cancelBack();
		setText(value);
		setCaret(next);
		setPicking(true);
	};

	const pickModel = (one: Mentionable): void => {
		if (asking === null) return;
		setPicked((old) => (old.some((m) => m.name === one.name) ? old : [...old, one]));
		const before = text.slice(0, asking.at);
		const after = text.slice(caret);
		const space = after.startsWith(" ") ? "" : " ";
		const inserted = `@${one.name}${space}`;
		const next = `${before}${inserted}${after}`;
		const at = before.length + inserted.length + (after.startsWith(" ") ? 1 : 0);
		setText(next);
		setCaret(at);
		setPicking(false);
		setRemoved(null);
		back(at);
	};

	const pickKey = (key: string): void => {
		const done = completed(text, caret, `@${key}`);
		setText(done.text);
		setCaret(done.caret);
		setPicking(false);
		back(done.caret);
	};

	const dropMention = (one: Mentionable): void => {
		const cut = withoutMention(text, one.name);
		const chunks =
			cut.chunks.length > 0
				? cut.chunks
				: [{ at: Math.min(caret, text.length), text: `@${one.name} ` }];
		setText(cut.text);
		setCaret((at) => Math.min(at, cut.text.length));
		setRemoved({ one, chunks });
	};

	const undoMention = (): void => {
		if (removed === null) return;
		const restoredMention = removed.one;
		setPicked((old) =>
			old.some((m) => m.name === restoredMention.name) ? old : [...old, restoredMention],
		);
		let restored = text;
		for (const chunk of [...removed.chunks].sort((a, b) => b.at - a.at)) {
			const at = Math.max(0, Math.min(chunk.at, restored.length));
			restored = `${restored.slice(0, at)}${chunk.text}${restored.slice(at)}`;
		}
		setText(restored);
		setCaret(restored.length);
		setPicking(false);
		setRemoved(null);
	};

	const chatSource = useCallback(async (): Promise<MentionSource> => {
		let read: MentionSource = { models: [], keys: [] };
		if (source !== undefined) {
			read = await source();
		} else if (ctx !== undefined && project !== undefined) {
			const listed = await ctx.call("orch_list_mentionable", { project });
			read = {
				models: mentionablesOf(listed),
				keys: [],
				renewing: asObject(listed).renewing === true,
			};
		}
		if (project !== undefined) rememberModelNames(project, read.models);
		return read;
	}, [ctx, project, source]);

	const addMentionsFrom = async (next: string): Promise<void> => {
		let models: readonly Mentionable[] = offered?.models ?? [];
		if (models.length === 0 && project !== undefined) {
			const cached = cachedModelNames(project);
			if (cached !== null) models = cached.map(mentionFromName);
		}
		const found = models.filter((one) => hasMention(next, one.name));
		if (found.length > 0) {
			setPicked((old) => [...old, ...found.filter((one) => !old.some((m) => m.name === one.name))]);
		}
	};

	const insertChatText = (answer: string): void => {
		const at = Math.max(0, Math.min(currentCaret.current, currentText.current.length));
		const next = `${currentText.current.slice(0, at)}${answer}${currentText.current.slice(at)}`;
		setText(next);
		const after = at + answer.length;
		setCaret(after);
		setPicking(false);
		back(after);
		void addMentionsFrom(answer);
	};

	const replaceChatText = (answer: string): void => {
		setReplaceUndo({ text: currentText.current, picked, replyTo });
		setText(answer);
		setCaret(answer.length);
		setPicking(false);
		setRemoved(null);
		void addMentionsFrom(answer);
	};

	const undoReplace = (): void => {
		if (replaceUndo === null) return;
		setText(replaceUndo.text);
		setPicked(replaceUndo.picked);
		setReplyTo(replaceUndo.replyTo);
		setCaret(replaceUndo.text.length);
		setReplaceUndo(null);
	};

	const add = async (): Promise<void> => {
		if (onAdd === undefined || busy || text.trim() === "") return;
		const sent = {
			item,
			kind,
			text,
			replyTo,
			picked,
			mentions: mentions.map((one) => one.name),
		};
		setBusy(true);
		setText("");
		setReplyTo(null);
		setPicked([]);
		setRemoved(null);
		setError(null);
		if (typeof localStorage !== "undefined") localStorage.removeItem(draftKey(sent.item));
		try {
			await onAdd({
				note_kind: sent.kind,
				text: sent.text,
				...(sent.replyTo === null ? {} : { reply_to: sent.replyTo }),
				...(sent.mentions.length === 0 ? {} : { mentions: sent.mentions }),
			});
		} catch (failure) {
			const message = messageOf(failure);
			if (sent.item === currentItem.current && open.current) {
				setError(message);
				const joined = joinDraft(sent.text, currentText.current);
				setText((now) => joinDraft(sent.text, now).text);
				setReplyTo((now) => sent.replyTo ?? now);
				setPicked((now) => [
					...sent.picked,
					...now.filter((one) => !sent.picked.some((m) => m.name === one.name)),
				]);
				setCaret((at) => at + joined.added);
			} else {
				if (open.current && sent.item !== currentItem.current) {
					const label = sent.item === undefined ? "this item" : aboutLabel(sent.item);
					setError(`Your comment on ${label} wasn't sent and is kept there: ${message}`);
				}
				if (sent.item !== undefined && typeof localStorage !== "undefined") {
					const existing = loadDraft(sent.item);
					const joined = joinDraft(sent.text, existing?.text ?? "");
					localStorage.setItem(
						draftKey(sent.item),
						JSON.stringify({
							text: joined.text,
							kind: sent.kind,
							reply_to: sent.replyTo,
							mentions: [
								...new Set([...sent.picked.map((one) => one.name), ...(existing?.mentions ?? [])]),
							],
						}),
					);
				}
			}
		} finally {
			setBusy(false);
		}
	};

	const actOnRun = async (
		run: MentionRun,
		action: (id: string) => Promise<void>,
	): Promise<void> => {
		setBusyRun(run.id);
		try {
			await action(run.id);
			setError(null);
		} catch (failure) {
			setError(messageOf(failure));
		} finally {
			setBusyRun(null);
		}
	};

	const runLine = (run: MentionRun) => {
		const waiting = run.state === "waiting";
		const answering = run.state === "answering";
		const failed = run.state === "failed";
		const stopped = run.state === "stopped";
		const tokens =
			run.tokens_in !== null || run.tokens_out !== null
				? `${run.tokens_in ?? 0} tokens in, ${run.tokens_out ?? 0} tokens out`
				: "";
		const cost = run.cost_usd !== null ? `$${run.cost_usd}` : "";
		const usage = [tokens, cost].filter((one) => one !== "").join(" · ");
		return (
			<div className="mt-1 flex flex-wrap items-baseline gap-2 text-xs" key={run.id}>
				{(waiting || answering) && (
					<span>{`${run.name} is ${answering ? "answering" : "waiting"}…`}</span>
				)}
				{failed && (
					<span className="text-error">{`${run.name} could not answer: ${run.error}`}</span>
				)}
				{stopped && <span>{`${run.name} was stopped.`}</span>}
				{run.state === "answered" && usage !== "" && (
					<span className="opacity-70">{`${run.name}: ${usage}`}</span>
				)}
				{(waiting || answering) && onStopMention !== undefined && (
					<button
						className="btn btn-ghost btn-xs"
						disabled={busyRun === run.id}
						onClick={() => void actOnRun(run, onStopMention)}
						type="button"
					>
						Stop
					</button>
				)}
				{(failed || stopped) && onRetryMention !== undefined && (
					<button
						className="btn btn-ghost btn-xs"
						disabled={busyRun === run.id}
						onClick={() => void actOnRun(run, onRetryMention)}
						type="button"
					>
						Try again
					</button>
				)}
			</div>
		);
	};

	const draw = (note: Note, children: readonly Note[] = []) => (
		<li
			className="rounded-lg border border-base-content/20 p-2"
			key={note.id ?? `${note.at}-${note.author}-${note.text}`}
		>
			<p className="flex flex-wrap items-baseline gap-2 text-xs opacity-70">
				<span className="font-mono">{note.author}</span>
				<span className="badge badge-ghost badge-xs">{note.note_kind}</span>
				<span>{atOf(note.at)}</span>
			</p>
			<Markdown text={note.text} />
			{(note.runs ?? []).length > 0 && (
				<section aria-label="Mention answers" className="flex flex-col">
					{(note.runs ?? []).map(runLine)}
				</section>
			)}
			{(note.mentions ?? []).length > 0 && (
				<p className="text-xs opacity-70">
					Asked {note.mentions?.map((one) => `@${one.model}`).join(", ")}
				</p>
			)}
			{onAdd !== undefined && note.id != null && (
				<button
					aria-label={replyLabel(note.author, note.text)}
					className="btn btn-ghost btn-xs"
					onClick={() => {
						setReplyTo(note.id ?? null);
						box.current?.focus();
					}}
					type="button"
				>
					Reply
				</button>
			)}
			{note.id != null && children.length > 0 && (
				<ol aria-label="Replies" className="ml-4 mt-2 flex flex-col gap-2">
					{children.map((one) => draw(one))}
				</ol>
			)}
		</li>
	);

	return (
		<Section id={id ?? ""} page={page ?? ""} title="Comments">
			{error !== null && <p className="text-xs text-error">{error}</p>}
			{notes.length === 0 ? (
				<p className="text-sm opacity-70">No notes yet.</p>
			) : (
				<ol aria-label="Comments" className="flex flex-col gap-2">
					{top.map((note) =>
						draw(
							note,
							notes.filter((one) => one.id !== note.id && rootOf(one) === note),
						),
					)}
				</ol>
			)}
			{onAdd !== undefined && (
				<div className="flex flex-col gap-2">
					{replyTo !== null && (
						<p className="text-xs opacity-70">
							Replying to {replyingTo?.author ?? "a note"}.{" "}
							<button className="link" onClick={() => setReplyTo(null)} type="button">
								Cancel reply
							</button>
						</p>
					)}
					<label className="flex items-center gap-2 text-xs">
						Kind
						<select
							aria-label="Kind"
							className="select select-xs select-bordered"
							onChange={(event) => setKind(event.target.value)}
							value={kind}
						>
							{KINDS.map((one) => (
								<option key={one} value={one}>
									{one}
								</option>
							))}
						</select>
					</label>
					<div className="rounded-lg border border-base-content/20 p-2">
						{mentions.length > 0 && (
							<div className="mb-1 flex flex-wrap gap-1">
								{mentions.map((one) => (
									<span className="badge badge-outline gap-1" key={one.name}>
										@{one.name}
										<button
											aria-label={`Remove @${one.name}`}
											onClick={() => dropMention(one)}
											type="button"
										>
											×
										</button>
									</span>
								))}
							</div>
						)}
						{removed !== null && (
							<button className="btn btn-ghost btn-xs" onClick={undoMention} type="button">
								Undo
							</button>
						)}
						<textarea
							aria-label="Comment"
							ref={box}
							className="textarea textarea-ghost w-full"
							onChange={(event) => {
								change(
									event.target.value,
									event.target.selectionStart ?? event.target.value.length,
								);
							}}
							onKeyDown={(event) => {
								if (event.key === "Escape") setPicking(false);
								if (event.key.toLowerCase() === "j" && (event.ctrlKey || event.metaKey)) {
									event.preventDefault();
									if (ctx !== undefined) {
										setQuote("");
										setChatOpen(true);
									}
								}
							}}
							onSelect={(event) => {
								setCaret(event.currentTarget.selectionStart ?? event.currentTarget.value.length);
							}}
							placeholder="Write a comment, or @ a model, task, feature or question"
							value={text}
						/>
					</div>
					{asking !== null &&
						offered !== null &&
						(shownModels.length > 0 || shownKeys.length > 0) && (
							<section
								aria-label="Completions"
								className="flex flex-col gap-1 rounded-box border border-base-content/20 p-1 text-xs"
							>
								{shownModels.length > 0 && (
									<section aria-label="Models">
										<p className="font-semibold opacity-60">Models</p>
										{shownModels.map((one) => (
											<button
												className="btn btn-ghost btn-xs justify-start"
												key={`m-${one.name}`}
												onClick={() => pickModel(one)}
												type="button"
											>
												{one.name}{" "}
												<span className="opacity-60">{one.host ?? one.provider ?? one.runner}</span>
												{one.costs_money === true && (
													<span className="badge badge-warning badge-xs">paid</span>
												)}
												{one.costs_money === false && (
													<span className="badge badge-success badge-xs">free</span>
												)}
												{one.costs_money === null && (
													<span className="badge badge-ghost badge-xs">cost unknown</span>
												)}
											</button>
										))}
									</section>
								)}
								{shownKeys.length > 0 && (
									<section aria-label="Keys">
										<p className="font-semibold opacity-60">Tasks, features and questions</p>
										{shownKeys.slice(0, 20).map((key) => (
											<button
												className="btn btn-ghost btn-xs justify-start"
												key={`k-${key}`}
												onClick={() => pickKey(key)}
												type="button"
											>
												@{key}
											</button>
										))}
									</section>
								)}
							</section>
						)}
					{asking !== null &&
						offered !== null &&
						shownModels.length === 0 &&
						shownKeys.length === 0 && (
							<p className="text-xs opacity-70">Nothing matches @{asking.token}.</p>
						)}
					<div className="flex flex-wrap items-center gap-1">
						<button
							className="btn btn-xs btn-outline"
							disabled={busy || text.trim() === ""}
							onClick={() => void add()}
							type="button"
						>
							Add comment
						</button>
						{ctx !== undefined && (
							<button
								className="btn btn-xs btn-ghost"
								onClick={() => {
									setQuote("");
									setChatOpen(true);
								}}
								title="Chat about this (Ctrl+J)"
								type="button"
							>
								Chat about this
							</button>
						)}
						{replaceUndo !== null && (
							<button className="btn btn-ghost btn-xs" onClick={undoReplace} type="button">
								Undo
							</button>
						)}
					</div>
					{selected !== "" && ctx !== undefined && (
						<button
							className="btn btn-xs btn-primary fixed z-50"
							onClick={() => {
								setQuote(selected);
								setSelected("");
								setChatOpen(true);
							}}
							style={{ left: selectedPos.x, top: selectedPos.y }}
							type="button"
						>
							Ask about this
						</button>
					)}
					{chatOpen && ctx !== undefined && (
						<CommentChat
							ctx={ctx}
							draft={text}
							item={item ?? page ?? "page"}
							note={replyTo}
							onClose={() => setChatOpen(false)}
							onInsert={insertChatText}
							onReplace={replaceChatText}
							quote={quote}
							source={chatSource}
						/>
					)}
				</div>
			)}
		</Section>
	);
}
