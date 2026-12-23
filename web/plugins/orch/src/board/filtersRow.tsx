import type { UIContext } from "@udl/ui-sdk";
import { useLayoutEffect, useRef } from "react";
import { BOARD, filterPath, filtersOf } from "./filters";
import { isState, STATES, type State } from "./states";

/** The quick state filters (45.1): what a person starts, what is under way, and all of it. */
const OPEN_STATES: readonly State[] = ["open", "queued"];
const PROGRESS_STATES: readonly State[] = ["in_progress", "blocked", "ready"];

/** Whether a filter's states are exactly these, in any order. */
function sameStates(given: readonly State[], wanted: readonly State[]): boolean {
	return given.length === wanted.length && wanted.every((one) => given.includes(one));
}

/** The board's filters: its states, text in a task's title, and which view is drawn. */
export function Filters({
	search,
	navigate,
}: {
	readonly search: Readonly<Record<string, string>>;
	readonly navigate?: UIContext["navigate"] | undefined;
}) {
	const { states, text, view } = filtersOf(search);
	const box = useRef<HTMLInputElement>(null);
	// (The URL is the truth: Back and Forward give the box its text again — when its text changes,
	// and never on the first draw, where `defaultValue` has already put it there. A passive effect
	// runs after the commit, so a first-draw write can land after a person has typed, putting the
	// URL's text back over it (29.4-flake-2: how the board's test failed on CI). A layout effect
	// writes with the commit, before any event can.)
	const given = useRef(text);
	useLayoutEffect(() => {
		const node = box.current;
		if (node !== null && given.current !== text) {
			given.current = text;
			// (A search the box made itself leaves the node alone: a programmatic write of the
			// value it already holds is invisible on screen but clears the browser's undo history.)
			if (node.value !== text) {
				node.value = text;
			}
		}
	}, [text]);
	const go = (change: Parameters<typeof filterPath>[2]): void => {
		navigate?.(filterPath(BOARD, search, change));
	};
	const single = states.length === 1 ? states[0] : "";
	return (
		<div className="flex flex-wrap items-end gap-2">
			<fieldset aria-label="View" className="m-0 flex flex-wrap items-center gap-1 border-0 p-0">
				<button
					aria-pressed={view === "panes"}
					className="btn btn-xs btn-outline"
					onClick={() => {
						go({ view: "panes" });
					}}
					type="button"
				>
					Panes
				</button>
				<button
					aria-pressed={view === "states"}
					className="btn btn-xs btn-outline"
					onClick={() => {
						go({ view: "states" });
					}}
					type="button"
				>
					By state
				</button>
			</fieldset>
			<fieldset
				aria-label="Quick state filters"
				className="m-0 flex flex-wrap items-center gap-1 border-0 p-0"
			>
				<button
					aria-pressed={sameStates(states, OPEN_STATES)}
					className="btn btn-xs btn-outline"
					onClick={() => {
						go({ states: OPEN_STATES });
					}}
					type="button"
				>
					Open
				</button>
				<button
					aria-pressed={sameStates(states, PROGRESS_STATES)}
					className="btn btn-xs btn-outline"
					onClick={() => {
						go({ states: PROGRESS_STATES });
					}}
					type="button"
				>
					In progress
				</button>
				<button
					aria-pressed={states.length === 0}
					className="btn btn-xs btn-outline"
					onClick={() => {
						go({ states: [] });
					}}
					type="button"
				>
					All
				</button>
			</fieldset>
			<label className="flex flex-col gap-1 text-xs">
				State
				<select
					aria-label="State"
					className="select select-sm select-bordered"
					onChange={(event) => {
						const value = event.target.value;
						go({ states: value !== "" && isState(value) ? [value] : [] });
					}}
					value={single}
				>
					<option value="">Every state</option>
					{STATES.map((one) => (
						<option key={one} value={one}>
							{one}
						</option>
					))}
				</select>
			</label>
			<label className="flex flex-col gap-1 text-xs">
				Text
				<input
					aria-label="Text"
					className="input input-sm input-bordered"
					// (The box is the browser's own, and the URL is written when the typing is done:
					// one history entry per search, not one per letter. It is not a React value,
					// because a keystroke and the blur that follows can be split by a render — a
					// store's read landing between them — and a value React owns would be put back
					// to the last render's text, losing what the person typed.)
					defaultValue={text}
					ref={box}
					onBlur={(event) => {
						if (event.target.value !== text) {
							go({ text: event.target.value });
						}
					}}
					onKeyDown={(event) => {
						if (event.key === "Enter" && event.currentTarget.value !== text) {
							go({ text: event.currentTarget.value });
						}
					}}
					placeholder="in a task's title"
					type="search"
				/>
			</label>
		</div>
	);
}
