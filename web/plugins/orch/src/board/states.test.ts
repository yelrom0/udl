import { describe, expect, it } from "vitest";
import type { components } from "../../../../packages/api/src/schema";
import { COLUMNS, columnOf } from "./states";

type State = components["schemas"]["State"];

/** Every generated state, with the column it belongs in (null: no column). */
const EXPECTED: Record<State, string | null> = {
	open: "todo",
	queued: "todo",
	in_progress: "in_progress",
	blocked: "blocked",
	ready: "ready",
	merged: "merged",
	done: "done",
	moved: null,
	cancelled: null,
};

describe("the board's state columns (45.1)", () => {
	it("puts every state from the generated State type in its column", () => {
		for (const [state, column] of Object.entries(EXPECTED)) {
			expect(columnOf(state)).toBe(column);
		}
	});

	it("lists the six columns in reading order, with To do holding open and queued", () => {
		expect(COLUMNS.map((one) => one.id)).toEqual([
			"todo",
			"in_progress",
			"blocked",
			"ready",
			"merged",
			"done",
		]);
		expect(COLUMNS.map((one) => one.title)).toEqual([
			"To do",
			"In progress",
			"Blocked",
			"Ready",
			"Merged",
			"Done",
		]);
		expect(COLUMNS[0]?.states).toEqual(["open", "queued"]);
	});
});
