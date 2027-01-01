/**
 * The text box with Vim's or Emacs' keys (45.47), on CodeMirror. It is loaded by `TextBox` when
 * somebody uses one, never by a page itself.
 *
 * It draws in a shadow root of its own: udl's page rules refuse the `<style>` elements that
 * CodeMirror adds to a page, and in a shadow root it adopts its style sheets instead.
 */

import { defaultKeymap, history, historyKeymap, isolateHistory } from "@codemirror/commands";
import { Annotation, Compartment, EditorState, Prec } from "@codemirror/state";
import { EditorView, keymap, placeholder as placeholderText } from "@codemirror/view";
import { EmacsHandler, emacs } from "@replit/codemirror-emacs";
import { getCM, Vim, vim } from "@replit/codemirror-vim";
import { useImperativeHandle, useLayoutEffect, useRef } from "react";
import type { Start, TextBoxProps } from "./TextBox";
import type { Typing } from "./typing";
import { vimUndo } from "./vimUndo";

/** What sends the text, by editor: `:w` and `C-x C-s` are the same for all of them. */
const sends = new WeakMap<EditorView, () => void>();

/** Press the button of the form that the box is in, as Enter does in a field with one line. */
function submit(host: HTMLElement): void {
	const form = host.closest("form");
	const button = form?.querySelector<HTMLButtonElement>('button[type="submit"]') ?? null;
	if (form !== null && button?.disabled !== true) {
		form.requestSubmit(button);
	}
}

/** Leave the box, once the `:` prompt has closed (closing it gives the editor the focus back). */
function leave(view: EditorView): void {
	setTimeout(() => view.contentDOM.blur());
}

interface VimEditor {
	readonly cm6: EditorView;
}

Vim.defineEx("write", "w", (cm: VimEditor) => sends.get(cm.cm6)?.());
Vim.defineEx("quit", "q", (cm: VimEditor) => leave(cm.cm6));
Vim.defineEx("wq", "wq", (cm: VimEditor) => {
	sends.get(cm.cm6)?.();
	leave(cm.cm6);
});
EmacsHandler.addCommands({
	udlSend: (handler: EmacsHandler) => sends.get(handler.view)?.(),
});
EmacsHandler.bindKey("C-x C-s", "udlSend");
// (It goes by a key's place on an American keyboard: a German C-y would undo instead of paste.
// Where the key says a letter, that letter counts.)
const byPlace = EmacsHandler.getKey;
EmacsHandler.getKey = (event) => {
	const [place = "", modifier = "", text = ""] = byPlace(event);
	return [/^[a-z]$/i.test(event.key) ? event.key.toLowerCase() : place, modifier, text];
};

/** A change that came from the page, not from typing: it isn't said back to the page. */
const fromPage = Annotation.define<boolean>();

/** The box's own size: a page's classes on it (a height, a smallest height) go before these. */
const SIZE = `:host {
	display: flex;
	flex-direction: column;
	min-height: calc(var(--rows) * 1lh + 1rem);
	max-height: 60vh;
	overflow: hidden;
	resize: vertical;
}`;

/** The box looks like the plain one: its host has the same classes, and the editor adds none. */
const look = EditorView.theme({
	"&": { backgroundColor: "transparent", flex: "1", minHeight: "0" },
	"&.cm-focused": { outline: "none" },
	".cm-scroller": { fontFamily: "inherit", lineHeight: "inherit", overflow: "auto" },
	".cm-content": { padding: "0", caretColor: "currentColor", minHeight: "100%" },
	".cm-line": { padding: "0" },
	".cm-placeholder": { color: "inherit", opacity: "0.5" },
	".cm-panels": { backgroundColor: "transparent", color: "inherit" },
	".cm-panels-bottom": {
		borderTop: "1px solid color-mix(in oklab, currentColor 20%, transparent)",
	},
	".cm-vim-panel": {
		backgroundColor: "transparent",
		fontFamily: "inherit",
		fontSize: "0.75rem",
		minHeight: "1.25rem",
		padding: "0",
	},
	// (The block caret is light pink in both themes, and hides a light letter under it: it gets the
	// text's colour instead, and its letter the page's.)
	".cm-fat-cursor": {
		background: "currentColor !important",
		WebkitTextFillColor: "var(--color-base-100, Canvas)",
	},
	"&:not(.cm-focused) .cm-fat-cursor": {
		background: "none !important",
		outline: "1px solid var(--color-base-content, CanvasText) !important",
		WebkitTextFillColor: "transparent",
	},
	".cm-vim-panel input": { backgroundColor: "transparent", color: "inherit", font: "inherit" },
});

const inserting = (view: EditorView): boolean => getCM(view)?.state.vim?.insertMode === true;

/** Whether Escape still means something to Vim here: a mode to leave, or a command half typed. */
function vimHolds(view: EditorView): boolean {
	const state = getCM(view)?.state.vim;
	if (state === undefined || state === null) {
		return false;
	}
	return state.insertMode || state.visualMode || state.status !== "";
}

/** What a page put beside the box, by a selector, in the page or the plugin's own root. */
function beside(host: HTMLElement, selector: string): HTMLElement | null {
	const root = host.getRootNode();
	return root instanceof Document || root instanceof ShadowRoot
		? root.querySelector<HTMLElement>(selector)
		: null;
}

/** The label a page put around the box or beside it: a label only knows the browser's own fields. */
function labelOf(host: HTMLElement): HTMLElement | null {
	const around = host.closest("label");
	if (around !== null || host.id === "") {
		return around;
	}
	return beside(host, `label[for="${CSS.escape(host.id)}"]`);
}

/** What a screen reader says of the box. Ids don't reach into its shadow root, so it gets the
 * words themselves. */
function attributesOf(props: TextBoxProps, host: HTMLElement): Record<string, string> {
	const attributes: Record<string, string> = { autocapitalize: "sentences", spellcheck: "true" };
	const name = props["aria-label"] ?? labelOf(host)?.textContent?.trim() ?? "";
	if (name !== "") {
		attributes["aria-label"] = name;
	}
	const described = (props["aria-describedby"] ?? "")
		.split(/\s+/)
		.filter((id) => id !== "")
		.map((id) => beside(host, `#${CSS.escape(id)}`)?.textContent?.trim() ?? "")
		.filter((words) => words !== "")
		.join(" ");
	if (described !== "") {
		attributes["aria-description"] = described;
	}
	if (props["aria-invalid"] === true) {
		attributes["aria-invalid"] = "true";
	}
	if (props.disabled === true) {
		attributes["aria-disabled"] = "true";
	}
	return attributes;
}

export interface EditorProps extends TextBoxProps {
	readonly typing: Typing;
	/** Where the caret was in the plain box that this takes the place of, if it had the focus. */
	readonly start: { current: Start | null };
}

export function Editor(props: EditorProps) {
	const { value, typing, placeholder, disabled, ref, start, rows = 2, className, id } = props;
	const host = useRef<HTMLDivElement>(null);
	const view = useRef<EditorView | null>(null);
	const now = useRef(props);
	const settings = useRef(new Compartment());
	const shown = useRef("");
	now.current = props;

	// biome-ignore lint/correctness/useExhaustiveDependencies: the editor is made once; what changes later reaches it through `now` and the effects below
	useLayoutEffect(() => {
		const element = host.current;
		if (element === null) {
			return;
		}
		const root = element.shadowRoot ?? element.attachShadow({ mode: "open" });
		// Escape is Vim's as long as it means something to it, so it doesn't close a dialog or a
		// list of the page's too.
		let held = false;
		const made = new EditorView({
			root,
			parent: root,
			state: EditorState.create({
				doc: value,
				extensions: [
					Prec.highest(
						EditorView.domEventHandlers({
							keydown: (event) => {
								if (held) {
									return false;
								}
								now.current.onKeyDown?.(event);
								return event.defaultPrevented;
							},
							blur: () => now.current.onBlur?.(),
						}),
					),
					typing === "vim" ? [vim({ status: true }), vimUndo(inserting)] : [emacs(), history()],
					keymap.of([...defaultKeymap, ...historyKeymap]),
					EditorView.lineWrapping,
					look,
					settings.current.of([]),
					EditorView.updateListener.of((update) => {
						if (update.transactions.some((one) => one.annotation(fromPage) === true)) {
							return;
						}
						const caret = update.state.selection.main.head;
						if (update.docChanged) {
							now.current.onText(update.state.doc.toString(), caret);
						} else if (update.selectionSet) {
							now.current.onCaret?.(caret);
						}
					}),
				],
			}),
		});
		view.current = made;
		sends.set(made, () => {
			const { onSend } = now.current;
			if (onSend === undefined) {
				submit(element);
			} else {
				onSend();
			}
		});
		const size = typeof CSSStyleSheet === "function" ? new CSSStyleSheet() : null;
		if (size !== null && "replaceSync" in size && "adoptedStyleSheets" in root) {
			size.replaceSync(SIZE);
			root.adoptedStyleSheets = [...root.adoptedStyleSheets, size];
		}

		// Tab goes to the next field, as in every other box: neither Vim nor Emacs gets it.
		const onTab = (event: Event): void => {
			if (event instanceof KeyboardEvent && event.key === "Tab") {
				now.current.onKeyDown?.(event);
				event.stopPropagation();
			}
		};
		const before = (event: Event): void => {
			held = event instanceof KeyboardEvent && event.key === "Escape" && vimHolds(made);
		};
		const after = (event: Event): void => {
			if (held) {
				held = false;
				event.stopPropagation();
			}
		};
		root.addEventListener("keydown", onTab, true);
		root.addEventListener("keydown", before, true);
		root.addEventListener("keydown", after);

		const label = labelOf(element);
		const onLabel = (event: MouseEvent): void => {
			if (!event.composedPath().includes(element)) {
				made.focus();
			}
		};
		label?.addEventListener("click", onLabel);

		const cm = getCM(made);
		if (typing === "vim" && cm !== null) {
			// (People click into a box to write.)
			Vim.handleKey(cm, "i", "user");
		}
		const was = start.current;
		start.current = null;
		if (was !== null) {
			const most = made.state.doc.length;
			made.dispatch({
				selection: { anchor: Math.min(was.from, most), head: Math.min(was.to, most) },
			});
			made.focus();
		}
		return () => {
			label?.removeEventListener("click", onLabel);
			root.removeEventListener("keydown", onTab, true);
			root.removeEventListener("keydown", before, true);
			root.removeEventListener("keydown", after);
			made.destroy();
			view.current = null;
			shown.current = "";
		};
	}, []);

	useLayoutEffect(() => {
		const made = view.current;
		if (made === null || made.state.doc.toString() === value) {
			return;
		}
		const caret = Math.min(made.state.selection.main.head, value.length);
		made.dispatch({
			changes: { from: 0, to: made.state.doc.length, insert: value },
			selection: { anchor: caret },
			annotations: [fromPage.of(true), isolateHistory.of("full")],
		});
	}, [value]);

	useLayoutEffect(() => {
		host.current?.style.setProperty("--rows", String(rows));
	}, [rows]);

	// (On every draw, because the words of a label or a description can change without the props.)
	useLayoutEffect(() => {
		const element = host.current;
		if (element === null) {
			return;
		}
		const attributes = attributesOf(now.current, element);
		const next = JSON.stringify([placeholder, disabled, attributes]);
		if (next === shown.current) {
			return;
		}
		shown.current = next;
		view.current?.dispatch({
			effects: settings.current.reconfigure([
				placeholderText(placeholder ?? ""),
				EditorState.readOnly.of(disabled === true),
				EditorView.editable.of(disabled !== true),
				EditorView.contentAttributes.of(attributes),
			]),
		});
	});

	useImperativeHandle(
		ref,
		() => ({
			focus: () => view.current?.focus(),
			setSelectionRange: (from, to) => {
				const made = view.current;
				const most = made?.state.doc.length ?? 0;
				made?.dispatch({
					selection: { anchor: Math.min(from, most), head: Math.min(to, most) },
					scrollIntoView: true,
				});
			},
		}),
		[],
	);

	return (
		<div
			ref={host}
			id={id}
			data-textbox={typing}
			data-unread={props["data-unread"]}
			className={className}
		/>
	);
}
