/** The account page's "Typing" card (45.47). */

import { fireEvent, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { preferences } from "../stores/preferences";
import { TypingSelect } from "./TypingSelect";

beforeEach(() => {
	vi.stubGlobal(
		"fetch",
		vi.fn(async () => new Response("{}", { status: 200 })),
	);
});

afterEach(() => {
	preferences.getState().clear();
	vi.unstubAllGlobals();
});

const select = (): HTMLSelectElement => screen.getByLabelText<HTMLSelectElement>("Typing mode");

describe("the typing mode's choice", () => {
	it("is Normal until somebody chooses, and offers all three", () => {
		render(<TypingSelect />);
		expect(select().value).toBe("normal");
		expect([...select().options].map((option) => option.text)).toEqual(["Normal", "Vim", "Emacs"]);
		expect(screen.queryByText(/Ctrl\+W/)).toBeNull();
	});

	it("shows what it does, by mode", async () => {
		render(<TypingSelect />);
		fireEvent.change(select(), { target: { value: "vim" } });
		expect(select().value).toBe("vim");
		expect(screen.getByText(/Insert mode/)).toBeTruthy();
		expect(screen.queryByText(/Ctrl\+W/)).toBeNull();
		fireEvent.change(select(), { target: { value: "emacs" } });
		expect(select().value).toBe("emacs");
		expect(screen.getByText(/Ctrl\+W/)).toBeTruthy();
		await vi.waitFor(() => expect(preferences.getState().values.typing).toEqual({ mode: "emacs" }));
	});

	it("shows Normal for a stored value it doesn't know", () => {
		preferences.setState({ values: { typing: { mode: "ed" } } });
		render(<TypingSelect />);
		expect(select().value).toBe("normal");
	});

	it("says on a phone that it types normally there", () => {
		vi.stubGlobal(
			"matchMedia",
			vi.fn(() => ({ matches: true })),
		);
		render(<TypingSelect />);
		expect(screen.getByText(/no keyboard/)).toBeTruthy();
	});
});
