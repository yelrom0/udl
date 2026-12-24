import { useEffect, useMemo, useState } from "react";
import { asArray, asFlag, asObject, asText, messageOf } from "../json";
import { Markdown } from "../markdown";
import type { Mentionable, Note } from "../model";
import type { JsonValue } from "@udl/ui-sdk";
import { Section } from "../sections";

const KINDS: readonly string[] = ["progress", "decision", "finding", "review"];

export interface CommentDraft {
	readonly note_kind: string;
	readonly text: string;
	readonly reply_to?: string | null;
	readonly mentions?: string[];
}

export interface CommentsProps {
	readonly notes: readonly Note[];
	readonly onAdd?: ((note: CommentDraft) => Promise<void>) | undefined;
	readonly source?: (() => Promise<readonly Mentionable[]>) | undefined;
	readonly id?: string | undefined;
	readonly page?: string | undefined;
	readonly item?: string | undefined;
}

function atOf(at: string): string {
	const when = new Date(at);
	return Number.isNaN(when.getTime()) ? at : when.toLocaleString();
}

function draftKey(item: string | undefined): string {
	return `udl-comments-draft:${item ?? "page"}`;
}

function loadDraft(item: string | undefined): { text: string; kind: string } | null {
	if (typeof localStorage === "undefined") return null;
	const raw = localStorage.getItem(draftKey(item));
	if (raw === null) return null;
	try {
		return JSON.parse(raw) as { text: string; kind: string };
	} catch {
		return null;
	}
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
			costs_money: asFlag(one.costs_money),
		};
	});
}

export function Comments({ page, notes, onAdd, source, id, item }: CommentsProps) {
	const [kind, setKind] = useState(() => loadDraft(item)?.kind ?? "progress");
	const [text, setText] = useState(() => loadDraft(item)?.text ?? "");
	const [replyTo, setReplyTo] = useState<string | null>(null);
	const [mentions, setMentions] = useState<readonly Mentionable[]>([]);
	const [offered, setOffered] = useState<readonly Mentionable[]>([]);
	const [query, setQuery] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);

	useEffect(() => {
		if (typeof localStorage !== "undefined") {
			localStorage.setItem(draftKey(item), JSON.stringify({ text, kind }));
		}
	}, [item, text, kind]);

	const top = useMemo(() => notes.filter((one) => !one.reply_to), [notes]);

	const openPicker = async (word: string): Promise<void> => {
		if (source === undefined) return;
		if (offered.length === 0) {
			try {
				setOffered(await source());
			} catch (failure) {
				setError(messageOf(failure));
				return;
			}
		}
		setQuery(word);
	};

	const change = (value: string): void => {
		setText(value);
		const match = /(?:^|\s)@([\w.-]*)$/.exec(value);
		if (match !== null) void openPicker(match[1] ?? "");
		else setQuery(null);
	};

	const choices = useMemo(() => {
		if (query === null) return [];
		const q = query.toLowerCase();
		return offered.filter((one) => one.name.toLowerCase().includes(q));
	}, [offered, query]);

	const pick = (one: Mentionable): void => {
		setMentions((old) => (old.some((m) => m.name === one.name) ? old : [...old, one]));
		setText((old) =>
			old.replace(/(?:^|\s)@([\w.-]*)$/, (whole) => (whole.startsWith(" ") ? " " : "")),
		);
		setQuery(null);
	};

	const add = async (): Promise<void> => {
		if (onAdd === undefined || busy || text.trim() === "") return;
		setBusy(true);
		try {
			await onAdd({
				note_kind: kind,
				text,
				...(replyTo === null ? {} : { reply_to: replyTo }),
				...(mentions.length === 0 ? {} : { mentions: mentions.map((one) => one.name) }),
			});
			setText("");
			setReplyTo(null);
			setMentions([]);
			setError(null);
			if (typeof localStorage !== "undefined") localStorage.removeItem(draftKey(item));
		} catch (failure) {
			setError(messageOf(failure));
		} finally {
			setBusy(false);
		}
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
			{(note.mentions ?? []).length > 0 && (
				<p className="text-xs opacity-70">
					Asked {note.mentions?.map((one) => `@${one.model}`).join(", ")}
				</p>
			)}
			{onAdd !== undefined && note.id != null && (
				<button
					className="btn btn-ghost btn-xs"
					onClick={() => setReplyTo(note.id ?? null)}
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
							notes.filter((one) => one.reply_to === note.id),
						),
					)}
				</ol>
			)}
			{onAdd !== undefined && (
				<div className="flex flex-col gap-2">
					{replyTo !== null && (
						<p className="text-xs opacity-70">
							Replying to a note.{" "}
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
					{mentions.length > 0 && (
						<div className="flex flex-wrap gap-1">
							{mentions.map((one) => (
								<span className="badge badge-outline gap-1" key={one.name}>
									@{one.name}
									<button
										aria-label={`Remove @${one.name}`}
										onClick={() => setMentions((old) => old.filter((m) => m.name !== one.name))}
										type="button"
									>
										×
									</button>
								</span>
							))}
						</div>
					)}
					<textarea
						aria-label="Comment"
						className="textarea textarea-bordered min-h-20"
						onChange={(event) => change(event.target.value)}
						placeholder="Write a comment, or @ a model"
						value={text}
					/>
					{query !== null && choices.length > 0 && (
						<ul
							aria-label="Models"
							className="menu menu-xs rounded-box border border-base-content/20 p-1"
						>
							{choices.map((one) => (
								<li key={one.name}>
									<button onClick={() => pick(one)} type="button">
										{one.name}{" "}
										<span className="opacity-60">{one.host ?? one.provider ?? one.runner}</span>
										{one.costs_money && <span className="badge badge-warning badge-xs">paid</span>}
									</button>
								</li>
							))}
						</ul>
					)}
					<button
						className="btn btn-xs btn-outline self-start"
						disabled={busy || text.trim() === ""}
						onClick={() => void add()}
						type="button"
					>
						Add comment
					</button>
				</div>
			)}
		</Section>
	);
}
