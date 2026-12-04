import type { UIContext } from "@udl/ui-sdk";
import { useEffect, useRef } from "react";
import { searchPath } from "./search";

/** What `<SearchBox>` is given: what it starts with, and where a search goes. */
export interface SearchBoxProps {
	/** The query the page is showing, if it is the search page. */
	readonly value?: string | undefined;
	/** Where a submitted search goes (`ctx.navigate`'s); without it the box is drawn only. */
	readonly navigate?: UIContext["navigate"] | undefined;
}

/**
 * The header's search box (29.15): a task's key or a word of its title, or `tag:<name>` for what
 * is tagged so. Enter goes to the search page; `/` puts the caret in it from anywhere on the
 * page, unless something else is being typed into (leaving it goes nowhere: a click is the
 * person's, not the box's).
 */
export function SearchBox({ value = "", navigate }: SearchBoxProps) {
	const box = useRef<HTMLInputElement>(null);
	// (The URL is the truth: Back and Forward give the box its text again, and the page's own
	// search leaves the node — and the caret — alone when it already says it.)
	useEffect(() => {
		const node = box.current;
		if (node !== null && node.value !== value) {
			node.value = value;
		}
	}, [value]);
	useEffect(() => {
		const listener = (event: KeyboardEvent): void => {
			if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) {
				return;
			}
			// (Inside the plugin's shadow root `document.activeElement` is the host, not what is
			// being typed into, so the event's own path is what says whether a field has the
			// caret — in the plugin or anywhere else on the page.)
			const [target] = event.composedPath();
			if (
				target instanceof HTMLInputElement ||
				target instanceof HTMLTextAreaElement ||
				(target instanceof HTMLElement && target.isContentEditable)
			) {
				return;
			}
			event.preventDefault();
			box.current?.focus();
		};
		window.addEventListener("keydown", listener);
		return () => {
			window.removeEventListener("keydown", listener);
		};
	}, []);
	const go = (): void => {
		navigate?.(searchPath(box.current?.value ?? ""));
	};
	return (
		<form
			className="join"
			onSubmit={(event) => {
				event.preventDefault();
				go();
			}}
		>
			<input
				ref={box}
				className="input input-sm input-bordered join-item w-56"
				type="search"
				name="q"
				placeholder="Find a task, or tag:bug"
				aria-label="Find a task, or tag:bug"
				defaultValue={value}
			/>
		</form>
	);
}
