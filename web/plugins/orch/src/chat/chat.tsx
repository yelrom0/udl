import type { PanelProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect } from "react";

import {
	aboutItem,
	aboutLabel,
	clearPlace,
	isWindowPath,
	parseAbout,
	putInComment,
	readPlace,
	rememberCommentChat,
	sendReturn,
	setPlace,
	subscribeReturn,
	useChatPlace,
	useCurrentAbout,
} from "../chatLink";
import { useChat, useChatRunners, useKeys } from "../hooks";
import { messageOf } from "../json";
import { KeyLink } from "../keyLink";
import { type Chat, isChatting, isOver } from "../model";
import { useSelectedProject } from "../stores/project";
import { Composer } from "./composer";
import { Failed, lastSaid, whyFailed } from "./failed";
import { Chats, Context } from "./header";
import { NewChat } from "./new";
import { Permission } from "./permission";
import { Transcript } from "./transcript";

/**
 * The chat (29.12): a person's own harness, in a panel of the shell's own — the transcript of
 * their conversation, what their harness is waiting on, and the composer.
 *
 * The panel is the shell's (a `panels` contribution): the same chat is drawn here, in the pop-out
 * window and after a reload, because the chat is udl's and the browser only remembers which one
 * it was showing.
 */
export const ChatPanel: Component<PanelProps> = ({ ctx, close, popOut }) => {
	const chat = useChat(ctx);
	const runners = useChatRunners(ctx);
	const keys = useKeys(ctx);
	const said = chat.chat;
	const inWindow = isWindowPath();
	const saidId = said?.id ?? "";
	const place = useChatPlace(saidId);
	const here = inWindow ? "window" : "panel";
	const about = aboutItem(said?.about);
	const aboutRef = parseAbout(about);
	const selected = useSelectedProject();
	const project = aboutRef?.project || selected;
	const currentItem = useCurrentAbout();
	const currentRef = parseAbout(currentItem ?? "");

	// (A panel opened with no place claimed is where the chat is shown; a box that claimed it
	// keeps it, and this panel shows only that the chat is open in the box. A window claims the
	// chat itself once it is open, so a blocked pop-up never leaves it saying "window".)
	useEffect(() => {
		if (saidId === "") return;
		if (inWindow || readPlace(saidId) === null) setPlace(saidId, here);
	}, [saidId, here, inWindow]);

	// (Leaving this view gives the chat back to whoever shows it next; a move to the window or
	// the box already set the new place, so only this view's own place is cleared. Depend on
	// the id only: a new chat object for every streamed line must not give the place up.)
	useEffect(() => {
		if (saidId === "") return;
		const id = saidId;
		const onHide = (): void => {
			if (readPlace(id) === here) clearPlace(id);
		};
		window.addEventListener("pagehide", onHide);
		return () => {
			window.removeEventListener("pagehide", onHide);
			if (readPlace(id) === here) clearPlace(id);
		};
	}, [saidId, here]);

	useEffect(() => {
		if (saidId === "") return;
		return subscribeReturn(saidId, () => {
			if (inWindow) window.close();
			else close();
		});
	}, [saidId, inWindow, close]);

	const returnToBox = (): void => {
		if (said === null) return;
		if (about !== "") rememberCommentChat(about, said.id);
		setPlace(said.id, "box");
		sendReturn(said.id);
		if (inWindow) window.close();
		else close();
	};

	const talkAbout = async (): Promise<void> => {
		if (said === null || currentItem === null) return;
		try {
			await ctx.call("orch_chat_about", { chat: said.id, item: currentItem });
			await chat.refresh();
			ctx.toast(`This chat is now about ${aboutLabel(currentItem)}`, "success");
		} catch (failure) {
			ctx.toast(messageOf(failure), "error");
		}
	};

	// (A chat that failed takes no more turns, so what was said goes to a new one like it. A chat
	// about an item works in a folder udl made for it, so the new one gets its own.)
	const sendAgain = async (failed: Chat, text: string): Promise<void> => {
		await chat.start({
			...(failed.provider === "" ? { runner: failed.runner } : { provider: failed.provider }),
			host: failed.host,
			directory: failed.about === null ? failed.directory : "",
			model: failed.model,
			text,
			...(failed.about === null ? {} : { about: failed.about }),
		});
	};

	const openWindow = (): void => {
		if (said === null) return;
		// (The window claims the place itself once it is open, so a blocked pop-up leaves the
		// panel showing the chat.)
		popOut();
	};

	return (
		<section
			className="flex h-full min-h-0 flex-col bg-base-100 text-base-content"
			aria-label="Chat"
		>
			<header className="flex flex-wrap items-center gap-2 border-b border-base-content/20 p-2">
				<h2 className="text-sm font-semibold">Chat</h2>
				<Chats chat={chat} />
				{aboutRef !== null && (
					<span className="flex items-center gap-1 text-xs opacity-70">
						About <KeyLink kind={aboutRef.kind} label={aboutRef.label} project={project} />
					</span>
				)}
				{said !== null && currentItem !== null && currentItem !== about && (
					<button type="button" className="btn btn-ghost btn-xs" onClick={() => void talkAbout()}>
						{`Talk about this ${currentRef?.kind ?? "item"}`}
					</button>
				)}
				<div className="ml-auto flex items-center gap-1">
					<button
						type="button"
						className="btn btn-ghost btn-xs"
						title="Start a new chat"
						aria-label="Start a new chat"
						onClick={() => {
							void chat.draft();
						}}
					>
						＋
					</button>
					{said !== null && (
						<button
							type="button"
							className="btn btn-ghost btn-xs hidden sm:inline-flex"
							title="Pop the chat out"
							aria-label="Pop the chat out"
							onClick={openWindow}
						>
							↗
						</button>
					)}
					<button
						type="button"
						className="btn btn-ghost btn-xs"
						title="Close the chat"
						aria-label="Close the chat"
						onClick={close}
					>
						×
					</button>
				</div>
			</header>
			{said !== null && <Context chat={said} />}
			{said !== null && about !== "" && place !== "box" && (
				<div className="px-3 pt-2">
					<button type="button" className="btn btn-outline btn-xs" onClick={returnToBox}>
						Return to comment box
					</button>
				</div>
			)}
			{chat.error !== null && <p className="px-3 py-2 text-sm text-error">{chat.error}</p>}
			{chat.readError !== null && <p className="px-3 py-2 text-sm text-error">{chat.readError}</p>}
			{said !== null && place === "box" && (
				<output className="flex flex-wrap items-center gap-1 px-3 py-2 text-sm opacity-70">
					<span>This chat is open in the comment box.</span>
					<button
						type="button"
						className="btn btn-ghost btn-xs"
						onClick={() => setPlace(said.id, here)}
					>
						Show it here
					</button>
				</output>
			)}
			<div className="min-h-0 flex-1 overflow-y-auto">
				{said === null && (
					<NewChat
						runners={runners.items}
						started={chat.loaded}
						onStart={async (request) => {
							await chat.start(request);
						}}
					/>
				)}
				{said !== null && place !== "box" && (
					<Transcript
						chat={said}
						ctx={ctx}
						project={project}
						onPutInComment={
							about === ""
								? undefined
								: (text) => {
										putInComment(about, text);
										ctx.toast(`Put in your comment for ${aboutLabel(about)}`, "success");
									}
						}
					/>
				)}
			</div>
			{said?.state === "failed" &&
				place !== "box" &&
				(whyFailed(said).missing ? (
					<Failed
						again="Start a chat elsewhere"
						chat={said}
						onAgain={() => {
							void chat.draft();
						}}
					/>
				) : (
					<Failed
						again="Send again"
						chat={said}
						onAgain={
							lastSaid(said.events) === ""
								? undefined
								: () => {
										void sendAgain(said, lastSaid(said.events));
									}
						}
					/>
				))}
			{said?.permission != null && place !== "box" && (
				<Permission
					chat={said}
					onAnswer={async (request, decision, message) => {
						await chat.answer(request, decision, message);
					}}
				/>
			)}
			{said !== null && place !== "box" && (
				<Composer
					keys={keys}
					busy={isChatting(said)}
					over={isOver(said)}
					pending={said.pending}
					onSend={async (text) => {
						await chat.send(text);
					}}
					onStop={async () => {
						// (Ending is not a turn's end: its harness stops and the conversation takes no
						// more turns, so it is asked, as every such change is.)
						const yes = await ctx.confirm(
							"End this chat? Its harness stops, and this conversation takes no more turns.",
							{ ok: "End chat", cancel: "Keep chatting" },
						);
						if (yes) {
							await chat.end();
						}
					}}
				/>
			)}
		</section>
	);
};
