import type { Chat } from "../model";

/** What is read of a chat that failed. */
type FailedChat = Pick<Chat, "last_error" | "host">;

/** How a missing program reads: as the machine says it, and as udl does. */
const MISSING = [
	/^\[Errno 2\] No such file or directory: '([^'/]+)'$/,
	/^(\S+) is not installed(?: there)?(?::|$)/,
];

/** Why a chat failed, in plain words. */
export interface Why {
	readonly says: string;
	/** What the program or the machine said, word for word (empty: nothing). */
	readonly detail: string;
	/** Whether the chat's program isn't on its machine, so trying there again can't help. */
	readonly missing: boolean;
}

export function whyFailed({ last_error, host }: FailedChat): Why {
	for (const pattern of MISSING) {
		const program = pattern.exec(last_error)?.[1];
		if (program !== undefined) {
			const where = host === "local" ? "udl's own machine" : host;
			return {
				says: `${program} isn't installed on ${where}.`,
				detail: last_error,
				missing: true,
			};
		}
	}
	return {
		says:
			last_error === ""
				? "The chat stopped, and its program didn't say why."
				: "The chat stopped because of an error.",
		detail: last_error,
		missing: false,
	};
}

/** The last thing the person said in a chat (empty: nothing), so it can be sent again. */
export function lastSaid(events: readonly Pick<Chat["events"][number], "kind" | "text">[]): string {
	return events.findLast((event) => event.kind === "said")?.text ?? "";
}

/** A chat that failed: why, and a way to go on (45.64). */
export function Failed({
	chat,
	hint,
	again,
	onAgain,
}: {
	readonly chat: FailedChat;
	/** What helps, when the person can do something about it. */
	readonly hint?: string | undefined;
	/** What the button says. */
	readonly again: string;
	/** What it does (none: there is nothing to send again). */
	readonly onAgain?: (() => void) | undefined;
}) {
	const why = whyFailed(chat);
	return (
		<div className="flex flex-col items-start gap-1 p-3 text-sm" role="alert">
			<p className="text-error">{why.says}</p>
			{hint !== undefined && <p>{hint}</p>}
			{why.detail !== "" && (
				<details className="text-xs opacity-70">
					<summary className="cursor-pointer">Details</summary>
					<p className="whitespace-pre-wrap break-words font-mono">{why.detail}</p>
				</details>
			)}
			{onAgain !== undefined && (
				<button className="btn btn-outline btn-xs" onClick={onAgain} type="button">
					{again}
				</button>
			)}
		</div>
	);
}
