/**
 * A small chat under the comment being written (66.3): quick starts, a model picker, the
 * person's questions and the model's answers, with Insert and Replace my draft. It is a chat of
 * 27.11, private to the person and listed with their past chats; each turn gets the item, the
 * thread and the draft as they are at that moment. Nothing is posted by itself.
 */

import { TextBox } from "@udl/ui";
import type { UIContext } from "@udl/ui-sdk";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { blocksOf } from "../chat/blocks";
import { Failed, lastSaid, whyFailed } from "../chat/failed";
import { Permission } from "../chat/permission";
import {
	clearPlace,
	readPlace,
	rememberPanelChat,
	sendReturn,
	setPlace,
	showInPanel,
	useChatPlace,
} from "../chatLink";
import { codeOf, messageOf } from "../json";
import { Markdown } from "../markdown";
import { type Chat, chatOf, chatsOf } from "../model";
import { scopedKey, workspaceHref } from "../workspace";
import type { MentionSource } from "./comments";

const MODEL_KEY = "udl-comments-model";

function keptModel(): string {
	try {
		return localStorage.getItem(MODEL_KEY) ?? "";
	} catch {
		return "";
	}
}

function keepModel(name: string): void {
	try {
		if (name !== "") localStorage.setItem(MODEL_KEY, name);
	} catch {
		// (Private mode: the choice lasts this visit.)
	}
}

function chatKey(item: string): string {
	return scopedKey(`udl-comments-chat:${item}`);
}

function keptChat(item: string): string {
	try {
		return localStorage.getItem(chatKey(item)) ?? "";
	} catch {
		return "";
	}
}

function keepChat(item: string, id: string): void {
	try {
		if (id === "") localStorage.removeItem(chatKey(item));
		else localStorage.setItem(chatKey(item), id);
	} catch {
		// (Private mode: the chat lasts this visit.)
	}
}

const QUICK_STARTS: readonly string[] = [
	"Explain the above",
	"Help me write this",
	"Add to it",
	"Shorten it",
];

const WATCHED: readonly string[] = [
	"orch.chat.event",
	"orch.chat.answered",
	"orch.chat.failed",
	"orch.chat.ended",
	"orch.chat.started",
	"orch.chat.permission",
];

export interface CommentChatProps {
	readonly ctx: UIContext;
	readonly item: string;
	readonly project?: string | undefined;
	readonly source?: (() => Promise<MentionSource>) | undefined;
	readonly draft: string;
	readonly quote: string;
	readonly note?: string | null;
	onInsert(text: string): void;
	onReplace(text: string): void;
	onClose(): void;
}

/** The comment box's chat (66.3). */
export function CommentChat({
	ctx,
	item,
	project = "",
	source,
	draft,
	quote,
	note,
	onInsert,
	onReplace,
	onClose,
}: CommentChatProps) {
	const [models, setModels] = useState<MentionSource["models"]>([]);
	const [modelName, setModelName] = useState(keptModel);
	const [chats, setChats] = useState<readonly Chat[]>([]);
	const [chat, setChat] = useState<Chat | null>(null);
	const [question, setQuestion] = useState("");
	const [asking, setAsking] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const [proposed, setProposed] = useState<string | null>(null);
	const chatId = useRef("");
	const timer = useRef<number | null>(null);
	const alive = useRef(true);
	chatId.current = chat?.id ?? chatId.current;
	const chatIdValue = chat?.id ?? "";
	const place = useChatPlace(chatIdValue);

	// (The box is where a chat about this item lives, unless a panel or window claimed it.)
	useEffect(() => {
		if (chatIdValue === "") return;
		if (readPlace(chatIdValue) === null) setPlace(chatIdValue, "box");
	}, [chatIdValue]);

	useEffect(() => {
		if (chatIdValue === "") return;
		const id = chatIdValue;
		const onHide = (): void => {
			if (readPlace(id) === "box") clearPlace(id);
		};
		window.addEventListener("pagehide", onHide);
		return () => {
			window.removeEventListener("pagehide", onHide);
			if (readPlace(id) === "box") clearPlace(id);
		};
	}, [chatIdValue]);

	const stopTimer = useCallback(() => {
		if (timer.current !== null) {
			window.clearInterval(timer.current);
			timer.current = null;
		}
	}, []);

	const loadChat = useCallback(
		async (id: string): Promise<void> => {
			if (id === "") {
				setChat(null);
				return;
			}
			try {
				const read = chatOf(await ctx.call("orch_chat_get", { chat: id }));
				if (alive.current) {
					setChat(read);
					setError(null);
				}
			} catch (failure) {
				const why = messageOf(failure);
				// (A chat udl says is gone is forgotten; udl away for a moment keeps the chat.)
				if (codeOf(failure) === "does_not_exist") {
					if (alive.current) {
						setChat(null);
						chatId.current = "";
						keepChat(item, "");
					}
				} else if (alive.current) {
					setError(why);
				}
			}
		},
		[ctx, item],
	);

	useEffect(() => {
		alive.current = true;
		return () => {
			alive.current = false;
			stopTimer();
		};
	}, [stopTimer]);

	// (The events say when a turn changed; while it runs, one slow read covers a missed event.)
	const running = chat !== null && (chat.state === "running" || chat.state === "starting");
	useEffect(() => {
		if (!running || chatId.current === "") {
			stopTimer();
			return;
		}
		const id = chatId.current;
		stopTimer();
		timer.current = window.setInterval(() => {
			void loadChat(id);
		}, 5000);
		return () => {
			stopTimer();
		};
	}, [running, loadChat, stopTimer]);

	useEffect(() => {
		let stopped = false;
		if (source === undefined) return;
		void (async () => {
			try {
				const read = await source();
				if (!stopped) {
					setModels(read.models);
					setModelName((old) => {
						if (read.models.some((one) => one.name === old)) return old;
						return read.models[0]?.name ?? "";
					});
				}
			} catch (failure) {
				if (!stopped) setError(messageOf(failure));
			}
		})();
		return () => {
			stopped = true;
		};
	}, [source]);

	useEffect(() => {
		let stopped = false;
		void (async () => {
			try {
				const listed = chatsOf(await ctx.call("orch_chat_list", {}));
				const mine = listed.filter((one) => one.about?.item === item);
				if (stopped) return;
				setChats(mine);
				if (chatId.current === "") {
					const remembered = keptChat(item);
					const found = mine.find((one) => one.id === remembered) ?? mine[0];
					if (found !== undefined) {
						chatId.current = found.id;
						keepChat(item, found.id);
						await loadChat(found.id);
					}
				}
			} catch (failure) {
				if (!stopped) setError(messageOf(failure));
			}
		})();
		return () => {
			stopped = true;
		};
	}, [ctx, item, loadChat]);

	useEffect(() => {
		const subscriptions = WATCHED.map((type) =>
			ctx.events.subscribe(type, (event) => {
				const data = event.data as Record<string, unknown>;
				const named = typeof data.chat === "string" ? data.chat : "";
				if (chatId.current === "" || (named !== "" && named !== chatId.current)) return;
				void loadChat(chatId.current);
			}),
		);
		return () => {
			for (const unsubscribe of subscriptions) unsubscribe();
		};
	}, [ctx, loadChat]);

	const chosen = useMemo(
		() => models.find((one) => one.name === modelName) ?? models[0] ?? null,
		[models, modelName],
	);

	const start = async (): Promise<Chat> => {
		if (chosen === null) throw new Error("No model is available to ask.");
		const provider = chosen.provider ?? "";
		const request = {
			...(provider !== ""
				? { provider, model: chosen.model || chosen.name }
				: { runner: chosen.runner ?? "claude-code", model: chosen.model || chosen.name }),
			host: chosen.host ?? "local",
			directory: "",
			about: {
				item,
				...(note === null || note === undefined ? {} : { note }),
				quote,
			},
		};
		const made = chatOf(await ctx.call("orch_chat_start", request));
		chatId.current = made.id;
		keepChat(item, made.id);
		setChat(made);
		setChats((old) => (old.some((one) => one.id === made.id) ? old : [made, ...old]));
		return made;
	};

	const send = async (again = ""): Promise<void> => {
		const said = again === "" ? question.trim() : again;
		if (said === "" || asking) return;
		setAsking(true);
		setError(null);
		// (What is in the box stays there when something else is sent again.)
		if (again === "") setQuestion("");
		setProposed(null);
		try {
			let current = chat;
			if (current === null || current.state === "ended" || current.state === "failed") {
				current = await start();
			}
			await ctx.call("orch_chat_send", {
				chat: current.id,
				text: said,
				draft,
				wait: false,
			});
			await loadChat(current.id);
			const after = chatOf(await ctx.call("orch_chat_get", { chat: current.id }));
			if (alive.current) setChat(after);
		} catch (failure) {
			if (alive.current) {
				setQuestion((old) => (old.trim() === "" ? said : old));
				setError(messageOf(failure));
			}
		} finally {
			if (alive.current) setAsking(false);
		}
	};

	const pickModel = (name: string): void => {
		setModelName(name);
		keepModel(name);
		if (chat?.state === "failed") {
			// (Its question goes back into the box: the chat it was asked in goes away.)
			const asked = lastSaid(chat.events);
			setQuestion((old) => (old.trim() === "" ? asked : old));
		}
		// (A chat's model is fixed at its start: another model is another chat.)
		chatId.current = "";
		keepChat(item, "");
		setChat(null);
		setProposed(null);
	};

	const pickChat = async (id: string): Promise<void> => {
		chatId.current = id;
		keepChat(item, id);
		await loadChat(id);
	};

	const blocks = chat === null ? [] : blocksOf(chat.events);

	return (
		<section
			aria-label="Comment chat"
			className="flex flex-col gap-2 rounded-lg border border-base-content/20 p-2 text-sm"
		>
			<header className="flex flex-wrap items-center gap-2">
				<h3 className="text-sm font-semibold">Chat about this comment</h3>
				<label className="flex items-center gap-1 text-xs">
					Model
					<select
						aria-label="Model"
						className="select select-xs select-bordered"
						onChange={(event) => pickModel(event.target.value)}
						value={chosen?.name ?? ""}
					>
						{models.length === 0 && <option value="">No model</option>}
						{models.map((one) => (
							<option key={one.name} value={one.name}>
								{one.name}
							</option>
						))}
					</select>
				</label>
				{chats.length > 0 && (
					<label className="flex items-center gap-1 text-xs">
						Past chats
						<select
							aria-label="Past comment chats"
							className="select select-xs select-bordered"
							onChange={(event) => {
								if (event.target.value !== "") void pickChat(event.target.value);
							}}
							value={chat?.id ?? ""}
						>
							{chat === null && <option value="">Choose a chat</option>}
							{chats.map((one) => (
								<option key={one.id} value={one.id}>
									{one.title === "" ? one.runner : one.title}
								</option>
							))}
						</select>
					</label>
				)}
				<div className="ml-auto flex flex-wrap items-center gap-1">
					{chat !== null && ctx.openPanel !== undefined && (
						<button
							className="btn btn-ghost btn-xs"
							onClick={() => {
								showInPanel(chat.id);
								setPlace(chat.id, "panel");
								ctx.openPanel?.("orch/chat");
							}}
							type="button"
						>
							Open in side panel
						</button>
					)}
					{chat !== null && (
						<button
							className="btn btn-ghost btn-xs hidden sm:inline-flex"
							onClick={() => {
								rememberPanelChat(chat.id);
								const opened = window.open(
									workspaceHref("/ui/panel/orch/chat"),
									"udl-panel-orch-chat",
									"popup=yes,width=480,height=900",
								);
								if (opened === null) {
									ctx.toast("The browser blocked the chat window.", "warning");
									return;
								}
								setPlace(chat.id, "window");
								ctx.closePanel?.("orch/chat");
							}}
							type="button"
						>
							Pop out
						</button>
					)}
					<button className="btn btn-ghost btn-xs" onClick={onClose} type="button">
						Close chat
					</button>
				</div>
			</header>
			{chat !== null && place === "panel" && (
				<output className="flex flex-wrap items-center gap-1 text-xs opacity-70">
					<span>This chat is open in the side panel.</span>
					<button
						className="btn btn-ghost btn-xs"
						onClick={() => setPlace(chat.id, "box")}
						type="button"
					>
						Bring it back
					</button>
				</output>
			)}
			{chat !== null && place === "window" && (
				<output className="flex flex-wrap items-center gap-1 text-xs opacity-70">
					<span>This chat is open in its own window.</span>
					<button
						className="btn btn-ghost btn-xs"
						onClick={() => {
							setPlace(chat.id, "box");
							sendReturn(chat.id);
						}}
						type="button"
					>
						Bring it back
					</button>
				</output>
			)}
			{quote !== "" && (
				<blockquote className="border-l-2 border-base-content/30 pl-2 text-xs opacity-70">
					{`Quoted: ${quote}`}
				</blockquote>
			)}
			<section aria-label="Quick starts" className="flex flex-wrap gap-1">
				{QUICK_STARTS.map((one) => (
					<button
						className="btn btn-ghost btn-xs"
						key={one}
						onClick={() => setQuestion(one)}
						type="button"
					>
						{one}
					</button>
				))}
			</section>
			{error !== null && (
				<p className="text-xs text-error" role="alert">
					{error}
				</p>
			)}
			{place !== "panel" && place !== "window" && (
				<section
					aria-label="Comment chat transcript"
					className="flex max-h-80 flex-col gap-2 overflow-y-auto"
				>
					{chat !== null && blocks.length === 0 && (
						<p className="text-xs opacity-70">
							{chat.last_text !== "" ? chat.last_text : "Nothing said yet."}
						</p>
					)}
					{blocks.map((block, index) => {
						const key = `${block.kind}-${index}`;
						if (block.kind === "said") {
							return (
								<p
									className="ml-6 self-end whitespace-pre-wrap rounded-lg bg-base-200 px-2 py-1"
									key={key}
								>
									{block.text}
								</p>
							);
						}
						if (block.kind === "text") {
							return (
								<section
									aria-label="Answer"
									className="flex flex-col gap-1 rounded-lg border border-base-content/10 p-2"
									key={key}
								>
									<Markdown compact ctx={ctx} project={project} text={block.text} />
									<div className="flex flex-wrap gap-1">
										<button
											className="btn btn-ghost btn-xs"
											onClick={() => onInsert(block.text)}
											type="button"
										>
											Insert
										</button>
										<button
											className="btn btn-ghost btn-xs"
											onClick={() => setProposed(block.text)}
											type="button"
										>
											Replace my draft
										</button>
									</div>
								</section>
							);
						}
						if (block.kind === "tool") {
							return (
								<p className="text-xs opacity-70" key={key}>
									{`${block.name}${block.summary === "" ? "" : ` — ${block.summary}`}${
										block.ok === false ? " (failed)" : ""
									}`}
								</p>
							);
						}
						return (
							<p className="text-xs text-warning" key={key}>
								{block.text}
							</p>
						);
					})}
					{running && <p className="text-xs opacity-70">The model is answering…</p>}
				</section>
			)}
			{chat?.state === "failed" && place !== "panel" && place !== "window" && (
				<Failed
					again="Send again"
					chat={chat}
					hint={
						whyFailed(chat).missing ? "Choose another model above, then send again." : undefined
					}
					onAgain={
						asking || lastSaid(chat.events) === ""
							? undefined
							: () => void send(lastSaid(chat.events))
					}
				/>
			)}
			{proposed !== null && (
				<section
					aria-label="Draft change"
					className="flex flex-col gap-1 rounded-lg border border-warning/40 p-2 text-xs"
				>
					<p className="font-semibold">Change to your draft</p>
					<p>
						<span className="opacity-70">Goes: </span>
						<span className="line-through">{draft === "" ? "(empty)" : draft}</span>
					</p>
					<p>
						<span className="opacity-70">Comes: </span>
						<span>{proposed}</span>
					</p>
					<div className="flex gap-1">
						<button
							className="btn btn-primary btn-xs"
							onClick={() => {
								onReplace(proposed);
								setProposed(null);
							}}
							type="button"
						>
							Accept
						</button>
						<button
							className="btn btn-ghost btn-xs"
							onClick={() => setProposed(null)}
							type="button"
						>
							Keep my draft
						</button>
					</div>
				</section>
			)}
			{chat !== null && chat.permission !== null && place !== "panel" && place !== "window" && (
				<Permission
					chat={chat}
					onAnswer={async (request, decision, message) => {
						await ctx.call("orch_chat_permission", {
							chat: chat.id,
							request,
							decision,
							...(message === undefined || message === "" ? {} : { message }),
						});
						await loadChat(chat.id);
					}}
				/>
			)}
			{place !== "panel" && place !== "window" && (
				<div className="flex items-end gap-1">
					<TextBox
						aria-label="Question"
						className="textarea textarea-bordered min-h-16 flex-1 text-sm"
						onText={setQuestion}
						onSend={() => void send()}
						onKeyDown={(event) => {
							if (event.key === "Enter" && !event.shiftKey) {
								event.preventDefault();
								void send();
							}
						}}
						placeholder="Ask about this comment…"
						value={question}
					/>
					<button
						className="btn btn-primary btn-xs"
						disabled={asking || question.trim() === ""}
						onClick={() => void send()}
						type="button"
					>
						{asking ? "Sending…" : "Send"}
					</button>
				</div>
			)}
			<p className="text-xs opacity-60">
				Each turn is given the item, the thread and your draft as they are then.
			</p>
		</section>
	);
}
