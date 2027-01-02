import type { UIContext } from "@udl/ui-sdk";
import { useState } from "react";
import { useChatModels } from "../hooks";
import type { StartChat } from "../stores/chat";
import { type ChatPick, firstPick, keepPick, offered, usedPicks } from "../stores/chatModels";
import { ModelPicker } from "./models";

/** What the form of a new chat is given. */
export interface NewChatProps {
	readonly ctx: UIContext;
	onStart(request: StartChat): Promise<void>;
}

/**
 * A chat with no chat yet (29.12, 45.66): what answers it, and for a program the folder it works
 * in. It begins with what was used last, or with a person's subscription. Without a folder a
 * program gets an empty one of udl's own.
 */
export function NewChat({ ctx, onStart }: NewChatProps) {
	const models = useChatModels(ctx);
	const [picked, setPicked] = useState<ChatPick | null>(null);
	const [asksFolder, setAsksFolder] = useState(false);
	const [directory, setDirectory] = useState("");
	const [starting, setStarting] = useState(false);

	const pick = picked ?? firstPick(models.groups, usedPicks());
	const ready = offered(models.groups, pick) !== null;

	const start = async (): Promise<void> => {
		if (pick === null || !ready) {
			return;
		}
		setStarting(true);
		try {
			keepPick(pick);
			await onStart(
				pick.runner === ""
					? { provider: pick.provider, host: "local", directory: "", model: pick.model }
					: {
							runner: pick.runner,
							host: pick.host,
							directory: directory.trim(),
							model: pick.model,
						},
			);
		} finally {
			setStarting(false);
		}
	};

	return (
		<form
			className="flex flex-col gap-3 p-3 text-sm"
			aria-label="A new chat"
			onSubmit={(event) => {
				event.preventDefault();
				void start();
			}}
		>
			<div className="flex flex-col gap-1">
				<span aria-hidden="true" className="text-xs opacity-70">
					Model
				</span>
				<ModelPicker onPick={setPicked} state={models} value={pick} />
			</div>
			{pick !== null && pick.runner === "" && (
				<p className="text-xs opacity-70">
					It reads udl as you do, and changes nothing. It has no files and no commands.
				</p>
			)}
			{pick !== null && pick.runner !== "" && !asksFolder && (
				<p className="flex flex-wrap items-baseline gap-x-2 text-xs">
					<span className="opacity-70">
						It works in an empty folder of its own, and asks you before it acts.
					</span>
					<button
						className="link"
						onClick={() => {
							setAsksFolder(true);
						}}
						type="button"
					>
						Choose a folder
					</button>
				</p>
			)}
			{pick !== null && pick.runner !== "" && asksFolder && (
				<label className="flex flex-col gap-1">
					<span className="text-xs opacity-70">
						{`Folder on ${pick.host === "local" ? "udl's own machine" : pick.host}`}
					</span>
					<input
						className="input input-bordered input-sm w-full font-mono"
						aria-label="Folder"
						placeholder="/work/udl"
						value={directory}
						onChange={(event) => {
							setDirectory(event.target.value);
						}}
					/>
				</label>
			)}
			<button
				type="submit"
				className="btn btn-primary btn-sm self-end"
				disabled={!ready || starting}
			>
				Start the chat
			</button>
		</form>
	);
}
