import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { inPlace, keysAbove, type Settled, SettledRow, useSettled } from "./settled";

/** A list's entry, as far as these tests need one. */
interface Thing {
	readonly key: string;
}
const keyOf = (one: Thing): string => one.key;
const list = (...keys: string[]): Thing[] => keys.map((key) => ({ key }));

/** What was settled: `key`, with the keys that stood above it, the nearest first. */
function settled(...rows: [key: string, above: readonly string[]][]): Map<string, Settled<Thing>> {
	return new Map(
		rows.map(([key, above]) => [key, { item: { key }, said: "Done", above, byKeyboard: false }]),
	);
}

describe("a settled row stands where it stood (45.45)", () => {
	it("names the keys above one, the nearest first", () => {
		expect(keysAbove(list("A-1", "A-2", "A-3"), "A-3", keyOf)).toEqual(["A-2", "A-1"]);
		expect(keysAbove(list("A-1", "A-2"), "A-1", keyOf)).toEqual([]);
		expect(keysAbove(list("A-1"), "A-9", keyOf)).toEqual([]);
	});

	it("puts one back that the list no longer has", () => {
		const shown = inPlace(list("A-1", "A-3"), settled(["A-2", ["A-1"]]), keyOf);

		expect(shown.map(keyOf)).toEqual(["A-1", "A-2", "A-3"]);
	});

	it("puts the first one back in front", () => {
		const shown = inPlace(list("A-2"), settled(["A-1", []]), keyOf);

		expect(shown.map(keyOf)).toEqual(["A-1", "A-2"]);
	});

	it("goes by the next one above when the nearest has left", () => {
		const shown = inPlace(list("A-1", "A-4"), settled(["A-3", ["A-2", "A-1"]]), keyOf);

		expect(shown.map(keyOf)).toEqual(["A-1", "A-3", "A-4"]);
	});

	it("keeps the order of several, whichever was settled first", () => {
		const shown = inPlace(
			list("A-4"),
			settled(["A-3", ["A-2", "A-1"]], ["A-1", []], ["A-2", ["A-1"]]),
			keyOf,
		);

		expect(shown.map(keyOf)).toEqual(["A-1", "A-2", "A-3", "A-4"]);
	});

	it("doesn't show one twice that the list still has", () => {
		const shown = inPlace(list("A-1", "A-2"), settled(["A-2", ["A-1"]]), keyOf);

		expect(shown.map(keyOf)).toEqual(["A-1", "A-2"]);
	});
});

describe("the row that was settled (45.45)", () => {
	beforeEach(() => {
		vi.useFakeTimers();
	});
	afterEach(() => {
		vi.useRealTimers();
	});

	function draw(over: Partial<Parameters<typeof SettledRow>[0]> = {}) {
		const gone = vi.fn();
		const undo = vi.fn();
		const view = render(
			<ul>
				<SettledRow
					busy={false}
					byKeyboard={false}
					id="A-1"
					onGone={gone}
					onUndo={undo}
					said="Done"
					{...over}
				>
					<span>Press the button</span>
				</SettledRow>
			</ul>,
		);
		return { gone, undo, view };
	}
	const pass = (ms: number): void => {
		act(() => {
			vi.advanceTimersByTime(ms);
		});
	};
	const row = (): HTMLElement => screen.getByRole("listitem");

	it("says what came of it, with Undo", () => {
		const { undo } = draw();

		expect(row().id).toBe("A-1");
		expect(row().textContent).toContain("Press the button");
		expect(row().textContent).toContain("Done");
		fireEvent.click(screen.getByRole("button", { name: "Undo" }));
		expect(undo).toHaveBeenCalledTimes(1);
	});

	it("fades after ten seconds, and is gone when it has faded", () => {
		const { gone } = draw();

		pass(9_999);
		expect(row().hasAttribute("data-leaving")).toBe(false);
		pass(1);
		expect(row().hasAttribute("data-leaving")).toBe(true);
		expect(gone).not.toHaveBeenCalled();
		pass(400);
		expect(gone).toHaveBeenCalledTimes(1);
	});

	it("stays while the pointer moves over it, and goes on counting when it leaves", () => {
		const { gone } = draw();
		pass(6_000);
		fireEvent.pointerMove(row());
		pass(60_000);
		expect(row().hasAttribute("data-leaving")).toBe(false);

		fireEvent.pointerLeave(row());
		pass(3_999);
		expect(row().hasAttribute("data-leaving")).toBe(false);
		pass(1);
		expect(row().hasAttribute("data-leaving")).toBe(true);
		pass(400);
		expect(gone).toHaveBeenCalledTimes(1);
	});

	it("doesn't vanish under the pointer: two seconds are left at least", () => {
		draw();
		pass(9_900);
		fireEvent.pointerMove(row());
		fireEvent.pointerLeave(row());

		pass(1_999);
		expect(row().hasAttribute("data-leaving")).toBe(false);
		pass(1);
		expect(row().hasAttribute("data-leaving")).toBe(true);
	});

	it("comes back when the pointer reaches it while it fades", () => {
		const { gone } = draw();
		pass(10_100);
		expect(row().hasAttribute("data-leaving")).toBe(true);

		fireEvent.pointerMove(row());

		expect(row().hasAttribute("data-leaving")).toBe(false);
		pass(5_000);
		expect(gone).not.toHaveBeenCalled();
	});

	it("stays while the keyboard is on it", () => {
		draw();
		const button = screen.getByRole("button", { name: "Undo" });
		act(() => button.focus());
		pass(60_000);
		expect(row().hasAttribute("data-leaving")).toBe(false);

		act(() => button.blur());
		pass(10_000);
		expect(row().hasAttribute("data-leaving")).toBe(true);
	});

	it("takes the focus when it was settled by keyboard, and leaves it alone otherwise", () => {
		const { view } = draw();
		expect(document.activeElement).toBe(document.body);
		view.unmount();

		draw({ byKeyboard: true });
		expect(document.activeElement).toBe(screen.getByRole("button", { name: "Undo" }));
	});

	it("stays while Undo is on its way, and takes no second click", () => {
		const { undo } = draw({ busy: true });

		const button = screen.getByRole<HTMLButtonElement>("button", { name: "Undoing…" });
		expect(button.disabled).toBe(true);
		fireEvent.click(button);
		expect(undo).not.toHaveBeenCalled();
		pass(60_000);
		expect(row().hasAttribute("data-leaving")).toBe(false);
	});

	it("goes at once with Done, also while the pointer is on it (45.68)", () => {
		const { gone, undo } = draw({ said: "Finished" });
		fireEvent.pointerMove(row());

		fireEvent.click(screen.getByRole("button", { name: "Done" }), { detail: 1 });

		expect(row().hasAttribute("data-leaving")).toBe(true);
		expect(screen.getByRole<HTMLButtonElement>("button", { name: "Undo" }).disabled).toBe(true);
		fireEvent.pointerMove(row());
		fireEvent.click(screen.getByRole("button", { name: "Undo" }));
		pass(399);
		expect(gone).not.toHaveBeenCalled();
		pass(1);
		expect(gone).toHaveBeenCalledTimes(1);
		expect(undo).not.toHaveBeenCalled();
	});

	it("takes no Done while Undo is on its way (45.68)", () => {
		const { gone } = draw({ busy: true });

		const done = screen.getByRole<HTMLButtonElement>("button", { name: "Done" });
		expect(done.disabled).toBe(true);
		fireEvent.click(done);
		pass(60_000);
		expect(gone).not.toHaveBeenCalled();
	});

	it("says what came of it in front, as text and not as a button (45.68)", () => {
		draw({ said: "Answered: Yes" });

		expect(row().textContent).toMatch(/^✓\s*Answered: YesPress the button/);
		expect(screen.queryByRole("button", { name: /Answered/ })).toBeNull();
	});

	describe("Done by keyboard (45.68)", () => {
		function several(keys: readonly string[], above = true) {
			const main = document.createElement("main");
			main.id = "main";
			main.tabIndex = -1;
			document.body.append(main);
			render(
				<ul>
					{above && (
						<li>
							<button type="button">above</button>
						</li>
					)}
					{keys.map((key) => (
						<SettledRow
							busy={false}
							byKeyboard={false}
							id={key}
							key={key}
							onGone={() => {}}
							onUndo={() => {}}
							said="Finished"
						>
							{key}
						</SettledRow>
					))}
				</ul>,
				{ container: main },
			);
			return main;
		}
		const done = (key: string): HTMLElement =>
			within(document.getElementById(key) as HTMLElement).getByRole("button", { name: "Done" });

		it("takes the focus to the next row", () => {
			several(["A-1", "A-2"]);
			act(() => done("A-1").focus());

			fireEvent.click(done("A-1"), { detail: 0 });

			expect(document.activeElement).toBe(
				within(document.getElementById("A-2") as HTMLElement).getByRole("button", {
					name: "Undo",
				}),
			);
		});

		it("takes it to the row above when none follows", () => {
			several(["A-1"]);
			act(() => done("A-1").focus());

			fireEvent.click(done("A-1"), { detail: 0 });

			expect(document.activeElement).toBe(screen.getByText("above"));
		});

		it("takes it to the page when it was the only row", () => {
			const main = several(["A-1"], false);
			act(() => done("A-1").focus());

			fireEvent.click(done("A-1"), { detail: 0 });

			expect(document.activeElement).toBe(main);
		});

		it("leaves it alone after a click", () => {
			several(["A-1", "A-2"]);

			fireEvent.click(done("A-1"), { detail: 1 });

			expect(document.activeElement).toBe(document.body);
		});
	});

	it("is a card of its own for a blocking question", () => {
		draw({ as: "section" });

		expect(screen.queryByRole("listitem")).toBeNull();
		expect(screen.getByText("Press the button").closest("section")?.id).toBe("A-1");
	});
});

describe("what a page knows of its settled rows (45.45)", () => {
	function Page() {
		const [project, setProject] = useState("udl");
		const settling = useSettled<Thing>(project);
		return (
			<>
				<button
					onClick={() => {
						settling.add("A-1", {
							item: { key: "A-1" },
							said: "Done",
							above: [],
							byKeyboard: false,
						});
					}}
					type="button"
				>
					add
				</button>
				<button onClick={() => settling.drop("A-1")} type="button">
					drop
				</button>
				<button onClick={() => setProject("other")} type="button">
					other project
				</button>
				<output>{[...settling.rows.keys()].join(" ")}</output>
			</>
		);
	}
	const kept = (): string | null => screen.getByRole("status").textContent;

	it("keeps one until it is dropped", () => {
		render(<Page />);
		fireEvent.click(screen.getByText("add"));
		expect(kept()).toBe("A-1");
		fireEvent.click(screen.getByText("drop"));
		expect(kept()).toBe("");
	});

	it("forgets them in another project", async () => {
		render(<Page />);
		fireEvent.click(screen.getByText("add"));
		fireEvent.click(screen.getByText("other project"));
		await waitFor(() => expect(kept()).toBe(""));
	});
});
