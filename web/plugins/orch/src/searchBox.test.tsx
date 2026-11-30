import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { queryOf, searchHref, searchPath, tagQuery } from "./search";
import { SearchBox } from "./searchBox";

describe("a search's paths", () => {
	it("asks for a tag with tag:<name>", () => {
		expect(tagQuery("bug")).toBe("tag:bug");
	});

	it("puts the query in the URL, encoded, and nothing for an empty one", () => {
		expect(searchPath("tag:bug")).toBe("/p/orch/search?q=tag%3Abug");
		expect(searchPath("  ")).toBe("/p/orch/search");
		expect(searchHref("a b")).toBe("/ui/p/orch/search?q=a%20b");
	});

	it("reads the query a page was given", () => {
		expect(queryOf({ q: " bug " })).toBe("bug");
		expect(queryOf({})).toBe("");
	});
});

describe("<SearchBox>", () => {
	it("goes to the search for what was typed, on Enter", () => {
		const navigate = vi.fn();
		render(<SearchBox navigate={navigate} />);
		const box = screen.getByRole("searchbox") as HTMLInputElement;

		fireEvent.change(box, { target: { value: "tag:bug" } });
		fireEvent.submit(box.form ?? box);

		expect(navigate).toHaveBeenCalledWith("/p/orch/search?q=tag%3Abug");
	});

	it("shows the query the page is on", () => {
		render(<SearchBox value="tag:bug" />);

		expect((screen.getByRole("searchbox") as HTMLInputElement).value).toBe("tag:bug");
	});

	it("leaves / alone in a field inside its shadow root, where document.activeElement is the host", () => {
		// (The plugin runs in a shadow root, so what has the caret is the host, not the field:
		// the event's own path is what says a field is being typed into.)
		const host = document.createElement("div");
		document.body.append(host);
		const root = host.attachShadow({ mode: "open" });
		const inside = document.createElement("div");
		root.append(inside);
		render(<SearchBox />, { container: inside });
		const box = root.querySelector('input[type="search"]');
		const note = document.createElement("input");
		root.append(note);
		note.focus();
		// (The premise: inside a shadow root the document's active element is the host.)
		expect(document.activeElement).toBe(host);

		const pressed = new KeyboardEvent("keydown", {
			key: "/",
			bubbles: true,
			composed: true,
			cancelable: true,
		});
		note.dispatchEvent(pressed);

		expect(pressed.defaultPrevented).toBe(false);
		expect(document.activeElement).not.toBe(box);
	});

	it("puts the caret in it when / is pressed, unless something is being typed into", () => {
		render(
			<>
				<SearchBox />
				<input aria-label="somewhere else" />
			</>,
		);
		const box = screen.getByRole("searchbox");

		// (A key goes to what has the caret and bubbles up to the window, as a browser sends it.)
		fireEvent.keyDown(document.body, { key: "/" });
		expect(document.activeElement).toBe(box);

		const elsewhere = screen.getByLabelText("somewhere else") as HTMLInputElement;
		elsewhere.focus();
		fireEvent.keyDown(elsewhere, { key: "/" });
		expect(document.activeElement).not.toBe(box);
	});
});
