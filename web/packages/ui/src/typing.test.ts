/** The typing mode (45.47): what the shell says on the page, read by every copy of the text box. */

import { act, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { hasKeyboard, setTyping, typingOf, useTyping } from "./typing";

afterEach(() => {
	setTyping("normal");
	vi.unstubAllGlobals();
});

/** A device whose main pointer is a finger, or not. */
function device(touch: boolean): void {
	vi.stubGlobal(
		"matchMedia",
		vi.fn(() => ({ matches: touch })),
	);
}

describe("the typing mode", () => {
	it("is what the preference says, and Normal for anything else", () => {
		expect(typingOf({ mode: "vim" })).toBe("vim");
		expect(typingOf({ mode: "emacs" })).toBe("emacs");
		for (const other of [undefined, null, "vim", { mode: "ed" }, { mode: 3 }, {}]) {
			expect(typingOf(other)).toBe("normal");
		}
	});

	it("is on the page's root element, and not there in Normal", () => {
		setTyping("vim");
		expect(document.documentElement.getAttribute("data-typing")).toBe("vim");
		setTyping("normal");
		expect(document.documentElement.hasAttribute("data-typing")).toBe(false);
	});

	it("reaches an open page at once", async () => {
		const { result } = renderHook(() => useTyping());
		expect(result.current).toBe("normal");
		await act(async () => setTyping("emacs"));
		expect(result.current).toBe("emacs");
		await act(async () => setTyping("normal"));
		expect(result.current).toBe("normal");
	});

	it("is always Normal where a finger is the main pointer: there is no Escape key", () => {
		device(true);
		setTyping("vim");
		expect(hasKeyboard()).toBe(false);
		expect(renderHook(() => useTyping()).result.current).toBe("normal");
	});

	it("is the chosen one with a mouse", () => {
		device(false);
		setTyping("vim");
		expect(hasKeyboard()).toBe(true);
		expect(renderHook(() => useTyping()).result.current).toBe("vim");
	});
});
