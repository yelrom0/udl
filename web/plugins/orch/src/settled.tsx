/**
 * ---------------
 * - settled.tsx -
 * ---------------
 *
 * A row that was just settled (45.45): an answered question, a finished to-do. It stays where it
 * is, lights up, says what came of it and offers Undo; then it fades and the rows below move up,
 * at once with its Done (45.68).
 * The page's list loses the row as soon as it is read again, so the page keeps it here until its
 * time is over.
 */

import { type ReactNode, useEffect, useRef, useState } from "react";

/** How long a settled row stands before it fades. */
const STAYS_MS = 10_000;
/** What is left of that at least once the pointer or the keyboard leaves it. */
const LEFT_AT_LEAST_MS = 2_000;
/** How long it fades (the transition in `index.css`). */
const FADES_MS = 400;

/** A row that was settled on this page. */
export interface Settled<T> {
	/** What the list had there. */
	readonly item: T;
	/** What came of it (`Answered: Yes`, `Finished`). */
	readonly said: string;
	/** The keys that stood above it, the nearest first: where it goes back to. */
	readonly above: readonly string[];
	/** Whether the keyboard settled it: then Undo takes the focus that the pressed button had. */
	readonly byKeyboard: boolean;
}

/** The settled rows of a page, by key. */
export interface Settling<T> {
	readonly rows: ReadonlyMap<string, Settled<T>>;
	add(key: string, row: Settled<T>): void;
	drop(key: string): void;
}

/** What was settled on this page in `project`; in another project it starts anew. */
export function useSettled<T>(project: string): Settling<T> {
	const [rows, setRows] = useState<ReadonlyMap<string, Settled<T>>>(() => new Map());
	useEffect(() => {
		void project;
		setRows(new Map());
	}, [project]);
	return {
		rows,
		add: (key, row) => {
			setRows((was) => new Map(was).set(key, row));
		},
		drop: (key) => {
			setRows((was) => {
				const left = new Map(was);
				left.delete(key);
				return left;
			});
		},
	};
}

/** The keys above `key` in `list`, the nearest first. */
export function keysAbove<T>(list: readonly T[], key: string, keyOf: (one: T) => string): string[] {
	const keys = list.map(keyOf);
	return keys.slice(0, Math.max(keys.indexOf(key), 0)).reverse();
}

/** `list` with the settled rows where they stood: each below the nearest of the rows that were
 * above it, or in front when none of them is left. */
export function inPlace<T>(
	list: readonly T[],
	rows: ReadonlyMap<string, Settled<T>>,
	keyOf: (one: T) => string,
): T[] {
	const shown = [...list];
	// (The upper ones first, so that one goes below another that was settled too.)
	const upperFirst = [...rows].sort(([, one], [, other]) => one.above.length - other.above.length);
	for (const [key, row] of upperFirst) {
		const keys = shown.map(keyOf);
		if (keys.includes(key)) {
			continue;
		}
		const neighbour = row.above.find((one) => keys.includes(one));
		shown.splice(neighbour === undefined ? 0 : keys.indexOf(neighbour) + 1, 0, row.item);
	}
	return shown;
}

/** What a settled row is given. */
export interface SettledRowProps {
	/** What it is in its page: an entry of a list, or a card of its own. */
	readonly as?: "li" | "section";
	/** Whether Undo is on its way. */
	readonly busy: boolean;
	readonly byKeyboard: boolean;
	/** What it was about: its key and title. */
	readonly children: ReactNode;
	readonly id: string;
	readonly said: string;
	onGone(): void;
	onUndo(): void;
}

/** What in a row can have the focus. */
const FOCUSABLE = "a[href], button:not(:disabled), input:not(:disabled), textarea:not(:disabled)";

/** Take the focus from `row`, which goes away, to the row after it, else the one before it, else
 * the page: it would be lost with the button that had it. */
function handOver(row: HTMLElement | null): void {
	const near = [row?.nextElementSibling, row?.previousElementSibling]
		.map((one) => one?.querySelector<HTMLElement>(FOCUSABLE))
		.find((one) => one !== null && one !== undefined);
	(near ?? document.getElementById("main"))?.focus();
}

/**
 * The row itself. Its time stands still while the pointer moves over it or the keyboard is on it,
 * so nobody loses the button while reaching for it. (Moves, not merely lies there: after a click
 * the pointer still rests where the answer was, and the row would never go.)
 */
export function SettledRow({
	as: Tag = "li",
	busy,
	byKeyboard,
	children,
	id,
	onGone,
	onUndo,
	said,
}: SettledRowProps) {
	const [pointed, setPointed] = useState(false);
	const [focused, setFocused] = useState(false);
	const [leaving, setLeaving] = useState(false);
	/** Whether somebody pressed Done: then nothing holds it any more. */
	const [finished, setFinished] = useState(false);
	const row = useRef<HTMLDivElement>(null);
	const left = useRef(STAYS_MS);
	const undo = useRef<HTMLButtonElement>(null);
	const gone = useRef(onGone);
	gone.current = onGone;
	const held = pointed || focused || busy;

	useEffect(() => {
		if (byKeyboard) {
			undo.current?.focus();
		}
	}, [byKeyboard]);
	useEffect(() => {
		// (A button that is switched off loses the focus, and no browser says so.)
		if (busy) {
			setFocused(false);
			setPointed(false);
		}
	}, [busy]);
	useEffect(() => {
		if (!finished) {
			return;
		}
		const fading = setTimeout(() => {
			gone.current();
		}, FADES_MS);
		return () => {
			clearTimeout(fading);
		};
	}, [finished]);
	useEffect(() => {
		if (finished) {
			return;
		}
		if (held) {
			setLeaving(false);
			return;
		}
		const since = Date.now();
		let fading: ReturnType<typeof setTimeout> | undefined;
		const standing = setTimeout(() => {
			setLeaving(true);
			fading = setTimeout(() => {
				gone.current();
			}, FADES_MS);
		}, left.current);
		return () => {
			clearTimeout(standing);
			clearTimeout(fading);
			left.current = Math.max(left.current - (Date.now() - since), LEFT_AT_LEAST_MS);
		};
	}, [held, finished]);

	return (
		<Tag
			className="udl-settled"
			data-leaving={leaving || finished || undefined}
			id={id}
			onBlur={() => {
				setFocused(false);
			}}
			onFocus={() => {
				setFocused(true);
			}}
			onPointerLeave={() => {
				setPointed(false);
			}}
			onPointerMove={() => {
				setPointed(true);
			}}
		>
			<div ref={row}>
				<div className="udl-lit my-1 flex flex-wrap items-center gap-2 rounded-box border border-base-content/20 border-l-4 border-l-success px-3 py-2 text-sm">
					<span className="min-w-0 font-medium wrap-anywhere">
						<span aria-hidden="true" className="mr-1 text-success">
							✓
						</span>
						{said}
					</span>
					{children}
					<button
						className="btn btn-sm btn-outline"
						disabled={busy || finished}
						onClick={onUndo}
						ref={undo}
						type="button"
					>
						{busy ? "Undoing…" : "Undo"}
					</button>
					<button
						className="btn btn-sm"
						disabled={busy || finished}
						onClick={(event) => {
							// (A click that no pointer made is the keyboard's.)
							if (event.detail === 0) {
								handOver(row.current?.parentElement ?? null);
							}
							setFinished(true);
						}}
						type="button"
					>
						Done
					</button>
				</div>
			</div>
		</Tag>
	);
}

/** What a screen reader is told, once for each change: the page draws it from the start, since a
 * status that arrives together with its text is often not read. */
export function SettledSaid({ text }: { readonly text: string }) {
	return <output className="sr-only">{text}</output>;
}
