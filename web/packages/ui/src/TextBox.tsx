/**
 * The one text box with more than one line (45.47). In Normal it is a plain `<textarea>`. With
 * Vim's or Emacs' keys it is an editor, whose code is loaded only when somebody uses one: until
 * it has arrived (or if it can't be loaded) the plain box is there and works.
 */

import { type Ref, useEffect, useImperativeHandle, useRef, useState } from "react";
import type { Editor } from "./editor";
import { type Typing, useTyping } from "./typing";

/** What a page reads of a key press, the plain box's and the editor's alike. */
export interface TextBoxKey {
	readonly key: string;
	readonly shiftKey: boolean;
	readonly ctrlKey: boolean;
	readonly metaKey: boolean;
	readonly altKey: boolean;
	preventDefault(): void;
}

/** What a page may do with the box. */
export interface TextBoxHandle {
	focus(): void;
	setSelectionRange(from: number, to: number): void;
}

export interface TextBoxProps {
	readonly value: string;
	/** The text after a change, and where the caret is in it. */
	readonly onText: (text: string, caret: number) => void;
	/** The caret moved. */
	readonly onCaret?: ((caret: number) => void) | undefined;
	/** What the box's own button does, for `:w` in Vim and `C-x C-s` in Emacs. In a form it is
	 * the form's button, without this. */
	readonly onSend?: (() => void) | undefined;
	/** A key, before the box has it: `preventDefault` keeps it from the box. An Escape that leaves
	 * one of Vim's modes isn't told. */
	readonly onKeyDown?: ((event: TextBoxKey) => void) | undefined;
	readonly onBlur?: (() => void) | undefined;
	readonly ref?: Ref<TextBoxHandle> | undefined;
	readonly id?: string | undefined;
	readonly className?: string | undefined;
	readonly placeholder?: string | undefined;
	readonly rows?: number | undefined;
	readonly disabled?: boolean | undefined;
	readonly "aria-label"?: string | undefined;
	readonly "aria-describedby"?: string | undefined;
	readonly "aria-invalid"?: boolean | undefined;
	readonly "data-unread"?: string | undefined;
}

/** The element that has the focus in a text box, from the one that a page finds in its DOM. */
export function fieldOf(box: HTMLElement): HTMLElement {
	return box.shadowRoot?.querySelector<HTMLElement>('[role="textbox"]') ?? box;
}

/** Where the caret was in the plain box when the editor took its place. */
export interface Start {
	readonly from: number;
	readonly to: number;
}

let arrived: typeof Editor | null = null;

/** The editor, once its code is here. */
function useEditor(typing: Typing): typeof Editor | null {
	const [editor, setEditor] = useState(() => arrived);
	useEffect(() => {
		if (typing === "normal" || editor !== null) {
			return;
		}
		let gone = false;
		import("./editor").then(
			(found) => {
				arrived = found.Editor;
				if (!gone) {
					setEditor(() => found.Editor);
				}
			},
			() => {
				// (It can't be loaded: the plain box stays, and the next one tries again.)
			},
		);
		return () => {
			gone = true;
		};
	}, [typing, editor]);
	return editor;
}

export function TextBox(props: TextBoxProps) {
	const typing = useTyping();
	const Loaded = useEditor(typing);
	const area = useRef<HTMLTextAreaElement>(null);
	const start = useRef<Start | null>(null);
	if (typing !== "normal" && Loaded !== null) {
		return <Loaded key={typing} {...props} typing={typing} start={start} />;
	}
	return <Plain {...props} area={area} start={start} />;
}

/** Where the caret is; at the end where a browser doesn't say. */
function selectionOf(area: HTMLTextAreaElement): Start {
	const end = area.value.length;
	return { from: area.selectionStart ?? end, to: area.selectionEnd ?? end };
}

function Plain({
	value,
	onText,
	onCaret,
	onSend: _,
	onKeyDown,
	onBlur,
	ref,
	area,
	start,
	...rest
}: TextBoxProps & {
	readonly area: { current: HTMLTextAreaElement | null };
	readonly start: { current: Start | null };
}) {
	useImperativeHandle(
		ref,
		() => ({
			focus: () => area.current?.focus(),
			setSelectionRange: (from, to) => area.current?.setSelectionRange(from, to),
		}),
		[area],
	);
	return (
		<textarea
			{...rest}
			ref={area}
			value={value}
			onFocus={(event) => {
				start.current = selectionOf(event.currentTarget);
			}}
			onChange={(event) => {
				start.current = selectionOf(event.target);
				onText(event.target.value, start.current.from);
			}}
			onSelect={(event) => {
				start.current = selectionOf(event.currentTarget);
				onCaret?.(start.current.from);
			}}
			onKeyDown={onKeyDown}
			onBlur={() => {
				start.current = null;
				onBlur?.();
			}}
		/>
	);
}
