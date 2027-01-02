import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { HeaderPopout } from "./HeaderPopout";

function draw(): void {
	render(
		<HeaderPopout id="probe" label="Probe" panelLabel="Probe panel" badge={0} icon={<span />}>
			<a href="/somewhere">A line</a>
			<p>Plain text</p>
		</HeaderPopout>,
	);
	fireEvent.click(screen.getByLabelText("Probe"));
}

describe("HeaderPopout", () => {
	it("stays open when something other than a link is clicked", () => {
		draw();
		const panel = screen.getByRole("dialog", { name: "Probe panel" });
		fireEvent.mouseDown(panel);
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBe(panel);
		fireEvent.click(screen.getByText("Plain text"));
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBe(panel);
		const text = screen.getByText("Plain text").firstChild;
		expect(text).not.toBeNull();
		text?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBe(panel);
	});

	it("stays open on keys other than Enter and on Enter outside a link", () => {
		draw();
		const panel = screen.getByRole("dialog", { name: "Probe panel" });
		const link = screen.getByRole("link", { name: "A line" });
		fireEvent.keyDown(link, { key: "a" });
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBe(panel);
		fireEvent.keyDown(screen.getByText("Plain text"), { key: "Enter" });
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBe(panel);
		const text = screen.getByText("Plain text").firstChild;
		expect(text).not.toBeNull();
		text?.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBe(panel);
	});

	// (The shell and each plugin have their own copy of this component, so the copies tell each
	// other through the page. Opening with the keyboard makes no click outside the first one.)
	it("closes when another one opens, also one of another copy of the component", async () => {
		draw();
		vi.resetModules();
		const other = await import("./HeaderPopout");
		expect(other.HeaderPopout).not.toBe(HeaderPopout);
		render(
			<other.HeaderPopout id="other" label="Other" panelLabel="Other panel" badge={0} icon="">
				<p>Something else</p>
			</other.HeaderPopout>,
		);

		fireEvent.click(screen.getByLabelText("Other"));

		expect(screen.getByRole("dialog", { name: "Other panel" })).toBeTruthy();
		expect(screen.queryByRole("dialog", { name: "Probe panel" })).toBeNull();
		fireEvent.click(screen.getByLabelText("Probe"));
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBeTruthy();
		expect(screen.queryByRole("dialog", { name: "Other panel" })).toBeNull();
	});

	it("says when it opens, and only then", () => {
		const onOpen = vi.fn();
		render(
			<HeaderPopout id="p" label="P" panelLabel="P panel" badge={3} icon="" onOpen={onOpen}>
				<p>Text</p>
			</HeaderPopout>,
		);
		expect(onOpen).not.toHaveBeenCalled();
		fireEvent.click(screen.getByLabelText("P"));
		expect(onOpen).toHaveBeenCalledTimes(1);
		fireEvent.click(screen.getByLabelText("P"));
		expect(onOpen).toHaveBeenCalledTimes(1);
	});

	it("shows its number in the colour it is given, red when none is", () => {
		const { container } = render(
			<>
				<HeaderPopout id="a" label="A" panelLabel="A panel" badge={1} icon="">
					a
				</HeaderPopout>
				<HeaderPopout id="b" label="B" panelLabel="B panel" badge={120} tone="warning" icon="">
					b
				</HeaderPopout>
			</>,
		);
		const [first, second] = container.querySelectorAll(".badge");
		expect(first?.classList.contains("badge-error")).toBe(true);
		expect(second?.classList.contains("badge-warning")).toBe(true);
		expect(second?.textContent).toBe("99+");
	});

	it("closes on Escape and on a click outside, and gives the focus back to its button", () => {
		draw();
		fireEvent.keyDown(document, { key: "a" });
		expect(screen.getByRole("dialog", { name: "Probe panel" })).toBeTruthy();
		fireEvent.keyDown(document, { key: "Escape" });
		expect(screen.queryByRole("dialog", { name: "Probe panel" })).toBeNull();
		expect(document.activeElement).toBe(screen.getByLabelText("Probe"));

		fireEvent.click(screen.getByLabelText("Probe"));
		fireEvent.mouseDown(document.body);
		expect(screen.queryByRole("dialog", { name: "Probe panel" })).toBeNull();
	});

	it("closes when Enter follows a link", () => {
		draw();
		fireEvent.keyDown(screen.getByRole("link", { name: "A line" }), { key: "Enter" });
		expect(screen.queryByRole("dialog", { name: "Probe panel" })).toBeNull();
	});
});
