import { describe, expect, it } from "vitest";
import { BOARD, filterPath, filtersOf } from "./filters";

describe("the board's filters, kept in the URL (29.4, 45.1)", () => {
	it("reads what the query says, and nothing when it says nothing", () => {
		expect(filtersOf({})).toEqual({ states: [], text: "", view: "panes" });
		expect(filtersOf({ states: "queued,blocked", text: "board" })).toEqual({
			states: ["queued", "blocked"],
			text: "board",
			view: "panes",
		});
		expect(filtersOf({ state: "queued", text: "board" })).toEqual({
			states: ["queued"],
			text: "board",
			view: "panes",
		});
		// (Anything else in the query is the shell's, not the board's.)
		expect(filtersOf({ tab: "2" })).toEqual({ states: [], text: "", view: "panes" });
	});

	it("reads the view, and ignores states it does not know", () => {
		expect(filtersOf({ view: "states" })).toEqual({ states: [], text: "", view: "states" });
		expect(filtersOf({ view: "nonsense" }).view).toBe("panes");
		expect(filtersOf({ states: "nonsense" }).states).toEqual([]);
		expect(filtersOf({ states: "open,nonsense,queued" }).states).toEqual(["open", "queued"]);
		expect(filtersOf({ states: "open,open" }).states).toEqual(["open"]);
	});

	it("writes a filter back into the query, and drops one that is cleared", () => {
		expect(filterPath(BOARD, {}, { states: ["queued"] })).toBe(`${BOARD}?states=queued`);
		expect(filterPath(BOARD, { states: "queued" }, { text: "a b" })).toBe(
			`${BOARD}?states=queued&text=a+b`,
		);
		expect(filterPath(BOARD, { states: "queued", text: "board" }, { text: "" })).toBe(
			`${BOARD}?states=queued`,
		);
		// (Everything cleared is the page with no query at all.)
		expect(filterPath(BOARD, { states: "queued" }, { states: [] })).toBe(BOARD);
	});

	it("writes a view, replacing the legacy state with states", () => {
		expect(filterPath(BOARD, {}, { view: "states" })).toBe(`${BOARD}?view=states`);
		expect(filterPath(BOARD, { view: "states" }, { view: "panes" })).toBe(BOARD);
		expect(filterPath(BOARD, { state: "queued" }, { text: "x" })).toBe(
			`${BOARD}?states=queued&text=x`,
		);
	});
});

describe("the board, opened on a project", () => {
	it("keeps the project in the query when a filter changes", () => {
		expect(filterPath(BOARD, { project: "udl" }, { states: ["queued"] })).toBe(
			`${BOARD}?states=queued&project=udl`,
		);
		expect(filterPath(BOARD, { project: "udl", states: "queued" }, { states: [] })).toBe(
			`${BOARD}?project=udl`,
		);
	});
});
