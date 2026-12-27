import { fireEvent, render, screen, within } from "@testing-library/react";
import { useState } from "react";
import { describe, expect, it } from "vitest";
import type { RunnerModel } from "../model";
import { FallbackList } from "./fallbacks";

const MODELS: readonly RunnerModel[] = [
	{ id: "one", name: "One" },
	{ id: "two", name: "Two" },
	{ id: "three", name: "Three" },
	{ id: "four", name: "Four" },
];

function Harness({ initial = ["two", "three"] }: { readonly initial?: readonly string[] }) {
	const [value, setValue] = useState<readonly string[]>(initial);
	return (
		<>
			<FallbackList models={MODELS} onChange={setValue} primary="one" value={value} />
			<output data-testid="value">{value.join(",")}</output>
		</>
	);
}

describe("the fallback models list (44.2)", () => {
	it("adds a model only when Add fallback is clicked, not on every select change", () => {
		render(<Harness />);
		const picker = screen.getByLabelText("Fallback models") as HTMLSelectElement;
		expect([...picker.options].map((one) => one.value)).toEqual(["", "four"]);
		expect(screen.queryByRole("option", { name: "One" })).toBeNull();
		expect(screen.queryByRole("option", { name: "Two" })).toBeNull();

		fireEvent.change(picker, { target: { value: "four" } });
		expect(screen.getByTestId("value").textContent).toBe("two,three");
		expect(screen.queryByRole("button", { name: "Remove four" })).toBeNull();

		fireEvent.click(screen.getByRole("button", { name: "Add fallback" }));
		expect(screen.getByTestId("value").textContent).toBe("two,three,four");
		expect(screen.getByRole("button", { name: "Remove four" })).toBeTruthy();
		// (Nothing is left to add, and choosing an existing model again changes nothing.)
		expect((screen.getByLabelText("Fallback models") as HTMLSelectElement).disabled).toBe(true);
	});

	it("does not add models while moving through the select with the keyboard", () => {
		render(<Harness />);
		const picker = screen.getByLabelText("Fallback models") as HTMLSelectElement;
		fireEvent.keyDown(picker, { key: "ArrowDown" });
		fireEvent.change(picker, { target: { value: "four" } });
		expect(screen.getByTestId("value").textContent).toBe("two,three");
		fireEvent.click(screen.getByRole("button", { name: "Add fallback" }));
		expect(screen.getByTestId("value").textContent).toBe("two,three,four");
	});

	it("moves a model by its up and down buttons and on the list item", () => {
		render(<Harness />);

		fireEvent.keyDown(screen.getByRole("button", { name: "Move three up" }), { key: "ArrowUp" });
		expect(screen.getByTestId("value").textContent).toBe("three,two");

		fireEvent.keyDown(screen.getByRole("button", { name: "Move three down" }), {
			key: "ArrowDown",
		});
		expect(screen.getByTestId("value").textContent).toBe("two,three");

		fireEvent.click(screen.getByRole("button", { name: "Move three up" }));
		expect(screen.getByTestId("value").textContent).toBe("three,two");
		fireEvent.click(screen.getByRole("button", { name: "Move three down" }));
		expect(screen.getByTestId("value").textContent).toBe("two,three");
	});

	it("moves a model by drag and drop, and removes one", () => {
		render(<Harness />);
		const list = within(screen.getByRole("list", { name: "Fallbacks in order" }));
		const from = list.getByRole("listitem", { name: "two" });
		const onto = list.getByRole("listitem", { name: "three" });

		fireEvent.dragStart(from);
		fireEvent.dragOver(onto);
		fireEvent.drop(onto);
		expect(screen.getByTestId("value").textContent).toBe("three,two");

		fireEvent.click(screen.getByRole("button", { name: "Remove three" }));
		expect(screen.getByTestId("value").textContent).toBe("two");
	});

	it("ignores an empty add, unrelated keys and drag end", () => {
		render(<Harness />);
		fireEvent.click(screen.getByRole("button", { name: "Add fallback" }));
		expect(screen.getByTestId("value").textContent).toBe("two,three");
		fireEvent.keyDown(screen.getByRole("button", { name: "Move three up" }), { key: "Enter" });
		fireEvent.keyDown(screen.getByRole("button", { name: "Move three down" }), { key: "Enter" });
		const list = within(screen.getByRole("list", { name: "Fallbacks in order" }));
		const from = list.getByRole("listitem", { name: "two" });
		fireEvent.dragStart(from);
		fireEvent.dragEnd(from);
		fireEvent.drop(list.getByRole("listitem", { name: "three" }));
		expect(screen.getByTestId("value").textContent).toBe("two,three");
	});
});
