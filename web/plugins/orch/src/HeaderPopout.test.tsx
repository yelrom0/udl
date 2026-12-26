import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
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

	it("closes when Enter follows a link", () => {
		draw();
		fireEvent.keyDown(screen.getByRole("link", { name: "A line" }), { key: "Enter" });
		expect(screen.queryByRole("dialog", { name: "Probe panel" })).toBeNull();
	});
});
