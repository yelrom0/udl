/**
 * The one text box with more than one line (45.47): today's `<textarea>` in Normal, and an editor
 * with Vim's or Emacs' keys when the person chose one.
 */

import { EditorView } from "@codemirror/view";
import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { createRef, type FormEvent, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { fieldOf, TextBox, type TextBoxHandle, type TextBoxProps } from "./TextBox";
import { setTyping } from "./typing";

// (jsdom lays nothing out: the editor asks for the place of its text and gets an empty one. It
// also calls itself Safari, for which the editor reads the selection through `execCommand`.)
beforeEach(() => {
	document.execCommand = () => false;
	const nowhere = { left: 0, right: 0, top: 0, bottom: 0, width: 0, height: 0, x: 0, y: 0 };
	Range.prototype.getClientRects = () => [] as unknown as DOMRectList;
	Range.prototype.getBoundingClientRect = () => ({ ...nowhere, toJSON: () => nowhere });
});

afterEach(async () => {
	await act(async () => setTyping("normal"));
});

type Shown = Partial<TextBoxProps> & { readonly start?: string };

/** A box whose text is kept as a page keeps it. */
function Box({ start = "", onText, ...rest }: Shown) {
	const [text, setText] = useState(start);
	return (
		<>
			<TextBox
				aria-label="Comment"
				{...rest}
				value={text}
				onText={(next, caret) => {
					setText(next);
					onText?.(next, caret);
				}}
			/>
			<output>{text}</output>
			<button type="button" onClick={() => setText("")}>
				Empty it
			</button>
		</>
	);
}

const said = (): string => document.querySelector("output")?.textContent ?? "";

/** The editor's own text element, inside its shadow root. */
async function editor(): Promise<HTMLElement> {
	return waitFor(() => {
		const found = [...document.querySelectorAll("[data-textbox]")]
			.map((host) => host.shadowRoot?.querySelector<HTMLElement>(".cm-content"))
			.find((one) => one !== null && one !== undefined);
		if (found === undefined || found === null) throw new Error("no editor yet");
		return found;
	});
}

function press(target: HTMLElement, key: string, more: KeyboardEventInit = {}): KeyboardEvent {
	const codes: Record<string, number> = { Escape: 27, Enter: 13, Tab: 9 };
	const event = new KeyboardEvent("keydown", {
		key,
		keyCode: codes[key] ?? key.toUpperCase().charCodeAt(0),
		bubbles: true,
		cancelable: true,
		composed: true,
		...more,
	});
	act(() => {
		target.dispatchEvent(event);
	});
	return event;
}

const type = (target: HTMLElement, keys: string): void => {
	for (const key of keys) press(target, key);
};

/** Write text where the caret is, as the browser does for keys that no mode takes. */
function write(content: HTMLElement, words: string): void {
	const view = EditorView.findFromDOM(content);
	if (view === null) throw new Error("no editor here");
	for (const letter of words) {
		act(() => view.dispatch(view.state.replaceSelection(letter), { userEvent: "input.type" }));
	}
}

/** Type into Vim's `:` prompt and press Enter. */
async function ex(content: HTMLElement, command: string): Promise<void> {
	press(content, ":", { shiftKey: true });
	const root = content.getRootNode() as ShadowRoot;
	const prompt = await waitFor(() => {
		const input = root.querySelector<HTMLInputElement>(".cm-vim-panel input");
		if (input === null) throw new Error("no prompt yet");
		return input;
	});
	prompt.value = command;
	press(prompt, "Enter");
}

describe("the text box in Normal", () => {
	it("is a plain textarea with what it was given", () => {
		const onText = vi.fn();
		const onCaret = vi.fn();
		const onKeyDown = vi.fn();
		const onBlur = vi.fn();
		render(
			<Box
				start="one"
				id="c"
				className="textarea w-full"
				placeholder="Write"
				rows={4}
				aria-describedby="said"
				aria-invalid
				onText={onText}
				onCaret={onCaret}
				onKeyDown={onKeyDown}
				onBlur={onBlur}
			/>,
		);
		const box = screen.getByLabelText<HTMLTextAreaElement>("Comment");
		expect(box.tagName).toBe("TEXTAREA");
		expect(box.id).toBe("c");
		expect(box.className).toBe("textarea w-full");
		expect(box.placeholder).toBe("Write");
		expect(box.rows).toBe(4);
		expect(box.getAttribute("aria-describedby")).toBe("said");
		expect(box.getAttribute("aria-invalid")).toBe("true");
		fireEvent.change(box, { target: { value: "one two", selectionStart: 7 } });
		expect(onText).toHaveBeenLastCalledWith("one two", 7);
		box.setSelectionRange(2, 2);
		fireEvent.select(box);
		expect(onCaret).toHaveBeenLastCalledWith(2);
		fireEvent.keyDown(box, { key: "j", ctrlKey: true });
		expect(onKeyDown.mock.calls[0]?.[0]).toMatchObject({ key: "j", ctrlKey: true });
		fireEvent.blur(box);
		expect(onBlur).toHaveBeenCalledOnce();
	});

	it("puts the caret at the end where a browser doesn't say where it is", () => {
		const onText = vi.fn();
		const onCaret = vi.fn();
		render(<Box onText={onText} onCaret={onCaret} />);
		const area = screen.getByLabelText("Comment");
		Object.defineProperty(area, "selectionStart", { configurable: true, get: () => null });
		Object.defineProperty(area, "selectionEnd", { configurable: true, get: () => null });
		fireEvent.change(area, { target: { value: "one" } });
		expect(onText).toHaveBeenLastCalledWith("one", 3);
		fireEvent.select(area);
		expect(onCaret).toHaveBeenLastCalledWith(3);
	});

	it("is focused and given a caret through its handle", () => {
		const box = createRef<TextBoxHandle>();
		render(<Box start="one two" ref={box} />);
		act(() => {
			box.current?.focus();
			box.current?.setSelectionRange(3, 3);
		});
		const area = screen.getByLabelText<HTMLTextAreaElement>("Comment");
		expect(document.activeElement).toBe(area);
		expect(area.selectionStart).toBe(3);
	});
});

it("gives the plain box itself as the element that has the focus", () => {
	render(<Box data-unread="" />);
	const area = screen.getByLabelText("Comment");
	expect(area.hasAttribute("data-unread")).toBe(true);
	expect(fieldOf(area)).toBe(area);
});

describe("the text box with Vim", () => {
	beforeEach(() => setTyping("vim"));

	it("opens in Insert mode and says so", async () => {
		render(<Box start="one" />);
		const content = await editor();
		const root = content.getRootNode() as ShadowRoot;
		expect(root.querySelector(".cm-vim-panel")?.textContent).toContain("INSERT");
		press(content, "Escape");
		expect(root.querySelector(".cm-vim-panel")?.textContent).toContain("NORMAL");
	});

	it("changes, undoes and sends with :w", async () => {
		const onSend = vi.fn();
		render(<Box start="one two" onSend={onSend} />);
		const content = await editor();
		press(content, "Escape");
		type(content, "0dw");
		expect(said()).toBe("two");
		type(content, "u");
		expect(said()).toBe("one two");
		await ex(content, "w");
		await waitFor(() => expect(onSend).toHaveBeenCalledOnce());
		expect(said()).toBe("one two");
	});

	it("keeps Escape to itself until it's in Normal mode", async () => {
		const outside = vi.fn();
		document.addEventListener("keydown", outside);
		try {
			render(<Box start="one" />);
			const content = await editor();
			press(content, "Escape");
			expect(outside).not.toHaveBeenCalled();
			press(content, "Escape");
			expect(outside).toHaveBeenCalledOnce();
		} finally {
			document.removeEventListener("keydown", outside);
		}
	});

	it("doesn't tell the page of an Escape that is Vim's: a list closes at the second one", async () => {
		const onKeyDown = vi.fn();
		render(<Box start="one" onKeyDown={onKeyDown} />);
		const content = await editor();
		press(content, "Escape");
		expect(onKeyDown).not.toHaveBeenCalled();
		press(content, "Escape");
		expect(onKeyDown).toHaveBeenCalledOnce();
	});

	it("presses its form's own button with :w, unless that is off", async () => {
		const onSubmit = vi.fn((event: FormEvent) => event.preventDefault());
		const form = (off: boolean) => (
			<form onSubmit={onSubmit}>
				<Box start="one" />
				<button type="submit" disabled={off}>
					Save
				</button>
			</form>
		);
		const { rerender } = render(form(true));
		const content = await editor();
		press(content, "Escape");
		await ex(content, "w");
		expect(onSubmit).not.toHaveBeenCalled();
		rerender(form(false));
		await ex(content, "w");
		expect(onSubmit).toHaveBeenCalledOnce();
	});

	it("does nothing with :w where there's nothing to send", async () => {
		render(<Box start="one" />);
		const content = await editor();
		press(content, "Escape");
		await ex(content, "w");
		expect(said()).toBe("one");
	});

	it("leaves the box with :q and keeps the text", async () => {
		const onSend = vi.fn();
		render(<Box start="one" onSend={onSend} />);
		const content = await editor();
		act(() => content.focus());
		press(content, "Escape");
		await ex(content, "q");
		const root = content.getRootNode() as ShadowRoot;
		await waitFor(() => expect(root.activeElement).toBeNull());
		expect(onSend).not.toHaveBeenCalled();
		expect(said()).toBe("one");
	});
});

describe("the text box with Vim, sent and left at once", () => {
	beforeEach(() => setTyping("vim"));

	it("does both with :wq", async () => {
		const onSend = vi.fn();
		render(<Box start="one" onSend={onSend} />);
		const content = await editor();
		act(() => content.focus());
		press(content, "Escape");
		await ex(content, "wq");
		expect(onSend).toHaveBeenCalledOnce();
		const root = content.getRootNode() as ShadowRoot;
		await waitFor(() => expect(root.activeElement).toBeNull());
	});
});

describe("the text box when its code can't be loaded", () => {
	it("stays the plain box, and works", async () => {
		vi.resetModules();
		vi.doMock("./editor", () => {
			throw new Error("offline");
		});
		try {
			const fresh = await import("./TextBox");
			setTyping("vim");
			const onText = vi.fn();
			render(<fresh.TextBox aria-label="Alone" value="one" onText={onText} />);
			await act(async () => {
				await new Promise((done) => setTimeout(done, 50));
			});
			const box = screen.getByLabelText<HTMLTextAreaElement>("Alone");
			expect(box.tagName).toBe("TEXTAREA");
			fireEvent.change(box, { target: { value: "one two" } });
			expect(onText).toHaveBeenCalledWith("one two", 7);
		} finally {
			vi.doUnmock("./editor");
		}
	});
});

describe("undo with Vim's keys", () => {
	beforeEach(() => {
		setTyping("vim");
		vi.useFakeTimers({ toFake: ["Date"] });
	});

	afterEach(() => {
		vi.useRealTimers();
	});

	/** Time passes: what is one step for Vim doesn't depend on how fast somebody types. */
	const wait = (): void => {
		vi.setSystemTime(Date.now() + 60_000);
	};

	async function vimOn(start: string): Promise<HTMLElement> {
		render(<Box start={start} />);
		const content = await editor();
		press(content, "Escape");
		return content;
	}

	it("takes a changed word back in one step, and brings it again", async () => {
		const content = await vimOn("one two three");
		type(content, "wciw");
		wait();
		write(content, "2");
		wait();
		write(content, "nd");
		press(content, "Escape");
		expect(said()).toBe("one 2nd three");
		type(content, "u");
		expect(said()).toBe("one two three");
		press(content, "r", { ctrlKey: true });
		expect(said()).toBe("one 2nd three");
	});

	it("takes back all that was typed in one go, new lines too", async () => {
		const content = await vimOn("");
		type(content, "i");
		write(content, "one");
		wait();
		press(content, "Enter");
		wait();
		write(content, "two");
		press(content, "Escape");
		expect(said()).toBe("one\ntwo");
		type(content, "u");
		expect(said()).toBe("");
	});

	it("keeps two commands two steps, however fast they were", async () => {
		const content = await vimOn("one two three");
		type(content, "dwx");
		type(content, "i");
		write(content, "b");
		press(content, "Escape");
		expect(said()).toBe("bwo three");
		type(content, "u");
		expect(said()).toBe("wo three");
		type(content, "u");
		expect(said()).toBe("two three");
		type(content, "u");
		expect(said()).toBe("one two three");
	});

	it("starts a new step where the caret was put somewhere else while typing", async () => {
		const content = await vimOn("");
		type(content, "i");
		write(content, "one");
		const view = EditorView.findFromDOM(content);
		act(() => view?.dispatch({ selection: { anchor: 0 }, userEvent: "select.pointer" }));
		write(content, "two");
		press(content, "Escape");
		expect(said()).toBe("twoone");
		type(content, "u");
		expect(said()).toBe("one");
	});

	it("brings back what was sent, apart from what is typed after it", async () => {
		const content = await vimOn("one");
		type(content, "i");
		fireEvent.click(screen.getByText("Empty it"));
		write(content, "two");
		press(content, "Escape");
		type(content, "u");
		expect(said()).toBe("");
		type(content, "u");
		expect(said()).toBe("one");
	});
});

describe("the text box with Emacs", () => {
	beforeEach(() => setTyping("emacs"));

	it("cuts a line, pastes it and sends with C-x C-s", async () => {
		const onSend = vi.fn();
		render(<Box start="one two" onSend={onSend} />);
		const content = await editor();
		press(content, "k", { ctrlKey: true });
		expect(said()).toBe("");
		press(content, "y", { ctrlKey: true });
		expect(said()).toBe("one two");
		press(content, "x", { ctrlKey: true });
		press(content, "s", { ctrlKey: true });
		expect(onSend).toHaveBeenCalledOnce();
	});

	it("cuts from where C-a goes, with the keys' own codes, and keeps the cut text for C-y", async () => {
		render(<Box start="one two" />);
		const content = await editor();
		act(() => content.focus());
		for (const [letter, code] of [
			["e", "KeyE"],
			["a", "KeyA"],
			["k", "KeyK"],
		] as const) {
			press(content, "Control", { ctrlKey: true, code: "ControlLeft" });
			press(content, letter, { ctrlKey: true, code });
		}
		expect(said()).toBe("");
		press(content, "y", { ctrlKey: true, code: "KeyY" });
		expect(said()).toBe("one two");
	});

	it("goes by the letter on a key, not by its place: a German Y sits where Z is here", async () => {
		render(<Box start="one two" />);
		const content = await editor();
		press(content, "k", { ctrlKey: true, code: "KeyK" });
		press(content, "y", { ctrlKey: true, code: "KeyZ" });
		press(content, "y", { ctrlKey: true, code: "KeyZ" });
		expect(said()).toBe("one twoone two");
	});

	it("goes by the place where Alt makes another character of the letter, as on a Mac", async () => {
		render(<Box start="one two" />);
		const content = await editor();
		press(content, "∂", { altKey: true, code: "KeyD" });
		expect(said()).toBe(" two");
	});
});

describe.each(["vim", "emacs"] as const)("the text box with %s", (mode) => {
	beforeEach(() => setTyping(mode));

	it("carries the name, the description and the state of the plain box", async () => {
		render(
			<Box
				aria-describedby="said"
				aria-invalid
				placeholder="Write"
				className="textarea w-full"
				id="c"
			/>,
		);
		const content = await editor();
		expect(content.getAttribute("aria-label")).toBe("Comment");
		expect(content.getAttribute("aria-invalid")).toBe("true");
		expect(content.getAttribute("role")).toBe("textbox");
		expect(content.textContent).toContain("Write");
		const host = (content.getRootNode() as ShadowRoot).host;
		expect(host.id).toBe("c");
		expect(host.classList.contains("textarea")).toBe(true);
	});

	it("says its description, and a new one when it changes: an id doesn't reach inside", async () => {
		const box = (why: string) => (
			<>
				<TextBox aria-label="Comment" aria-describedby="why" value="" onText={() => {}} />
				<p id="why">{why}</p>
			</>
		);
		const { rerender } = render(box("One on each line"));
		const content = await editor();
		expect(content.getAttribute("aria-description")).toBe("One on each line");
		rerender(box("This isn't JSON"));
		expect(content.getAttribute("aria-description")).toBe("This isn't JSON");
		rerender(box(""));
		expect(content.hasAttribute("aria-description")).toBe(false);
	});

	it("is found by what the page marks it with, and gives the element that has the focus", async () => {
		render(<Box data-unread="" />);
		const content = await editor();
		const host = document.querySelector<HTMLElement>("[data-unread]");
		expect(host === null ? null : fieldOf(host)).toBe(content);
	});

	it("is named and focused by its label, around it or beside it", async () => {
		render(
			<>
				<label htmlFor="beside">Beside</label>
				<TextBox id="beside" value="" onText={() => {}} />
			</>,
		);
		const content = await editor();
		expect(content.getAttribute("aria-label")).toBe("Beside");
		fireEvent.click(screen.getByText("Beside"));
		expect((content.getRootNode() as ShadowRoot).activeElement).toBe(content);
	});

	it("is named and focused by a label around it, and a click inside stays where it is", async () => {
		render(
			<label>
				<span>Around</span>
				<TextBox value="" onText={() => {}} />
			</label>,
		);
		const content = await editor();
		const root = content.getRootNode() as ShadowRoot;
		expect(content.getAttribute("aria-label")).toBe("Around");
		fireEvent.click(root.host);
		expect(root.activeElement).toBeNull();
		fireEvent.click(screen.getByText("Around"));
		expect(root.activeElement).toBe(content);
	});

	it("takes the focus and the caret over from the plain box", async () => {
		setTyping("normal");
		const onCaret = vi.fn();
		render(<Box start="one two" onCaret={onCaret} />);
		const area = screen.getByLabelText<HTMLTextAreaElement>("Comment");
		act(() => area.focus());
		area.setSelectionRange(3, 3);
		fireEvent.select(area);
		onCaret.mockClear();
		await act(async () => setTyping(mode));
		const content = await editor();
		expect((content.getRootNode() as ShadowRoot).activeElement).toBe(content);
		expect(onCaret).toHaveBeenLastCalledWith(3);
	});

	it("doesn't take the focus when the plain box didn't have it", async () => {
		setTyping("normal");
		render(<Box start="one two" />);
		await act(async () => setTyping(mode));
		const content = await editor();
		expect((content.getRootNode() as ShadowRoot).activeElement).toBeNull();
	});

	it("gives the page's own keys the first word", async () => {
		const send = vi.fn();
		render(
			<Box
				start="one"
				onKeyDown={(event) => {
					if (event.key === "Enter" && !event.shiftKey) {
						event.preventDefault();
						send();
					}
				}}
			/>,
		);
		const content = await editor();
		press(content, "Enter");
		expect(send).toHaveBeenCalledOnce();
		expect(said()).toBe("one");
		press(content, "Enter", { shiftKey: true });
		expect(send).toHaveBeenCalledOnce();
	});

	it("leaves Tab to the browser", async () => {
		render(<Box start="one" />);
		const content = await editor();
		expect(press(content, "Tab").defaultPrevented).toBe(false);
		expect(press(content, "Tab", { shiftKey: true }).defaultPrevented).toBe(false);
		expect(said()).toBe("one");
	});

	it("is as high as its rows say, also when they change", async () => {
		const { rerender } = render(<Box rows={4} />);
		const host = ((await editor()).getRootNode() as ShadowRoot).host as HTMLElement;
		expect(host.style.getPropertyValue("--rows")).toBe("4");
		rerender(<Box rows={7} />);
		expect(host.style.getPropertyValue("--rows")).toBe("7");
	});

	it("follows its value from outside without saying it back", async () => {
		const onText = vi.fn();
		render(<Box start="one" onText={onText} />);
		const content = await editor();
		fireEvent.click(screen.getByText("Empty it"));
		expect(content.querySelector(".cm-line")?.textContent).toBe("");
		expect(onText).not.toHaveBeenCalled();
	});

	it("takes the caret from its handle and tells where it is", async () => {
		const box = createRef<TextBoxHandle>();
		const onCaret = vi.fn();
		render(<Box start="one two" ref={box} onCaret={onCaret} />);
		await editor();
		act(() => {
			box.current?.focus();
			box.current?.setSelectionRange(3, 3);
		});
		expect(onCaret).toHaveBeenLastCalledWith(3);
		act(() => box.current?.setSelectionRange(99, 99));
		expect(onCaret).toHaveBeenLastCalledWith(7);
	});

	it("can't be typed in when it's disabled", async () => {
		render(<Box start="one" disabled />);
		const content = await editor();
		expect(content.getAttribute("contenteditable")).toBe("false");
		expect(content.getAttribute("aria-disabled")).toBe("true");
	});

	it("keeps the text when the mode changes under it", async () => {
		render(<Box start="one" />);
		await editor();
		await act(async () => setTyping("normal"));
		expect(screen.getByLabelText<HTMLTextAreaElement>("Comment").value).toBe("one");
	});
});
