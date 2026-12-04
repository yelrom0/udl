import { fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { Contents, type Entry, Section } from "./sections";

const ENTRIES: readonly Entry[] = [
	{ id: "spec", label: "Spec", children: [{ id: "spec-what-it-does", label: "What it does" }] },
	{ id: "tasks", label: "Tasks" },
	{ id: "notes", label: "Notes" },
];

describe("a page's contents", () => {
	beforeEach(() => {
		localStorage.clear();
	});

	it("links to each section by anchor, a spec's headings under it", () => {
		render(<Contents entries={ENTRIES} page="feature/29" />);
		const nav = screen.getByRole("navigation", { name: "Contents" });
		const links = Array.from(nav.querySelectorAll("a")).map((one) => [
			one.textContent,
			one.getAttribute("href"),
		]);
		expect(links).toEqual([
			["Spec", "#spec"],
			["What it does", "#spec-what-it-does"],
			["Tasks", "#tasks"],
			["Notes", "#notes"],
		]);
	});

	it("unfolds a section it links to", () => {
		render(
			<>
				<Contents entries={ENTRIES} page="feature/29" />
				<Section id="notes" page="feature/29" title="Notes">
					<p>the notes</p>
				</Section>
			</>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Notes" }));
		expect(screen.queryByText("the notes")).toBeNull();
		fireEvent.click(screen.getByRole("link", { name: "Notes" }));
		expect(screen.getByText("the notes")).toBeTruthy();
	});

	it("unfolds the section a spec's heading sits in, not the heading", async () => {
		render(
			<>
				<Contents entries={ENTRIES} page="feature/29" />
				<Section id="spec" page="feature/29" title="Spec">
					<p>the spec</p>
				</Section>
			</>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Spec" }));
		expect(screen.queryByText("the spec")).toBeNull();
		fireEvent.click(screen.getByRole("link", { name: "What it does" }));
		expect(screen.getByText("the spec")).toBeTruthy();
	});

	it("keeps a badge while it is folded, and hides an action", async () => {
		render(
			<Section
				actions={<button type="button">Edit</button>}
				badge={<span>7</span>}
				id="spec"
				page="feature/29"
				title="Spec"
			>
				<p>the spec</p>
			</Section>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Spec" }));
		expect(screen.getByText("7")).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Edit" })).toBeNull();
	});

	it("draws nothing when a page has no sections", () => {
		const { container } = render(<Contents entries={[]} page="feature/29" />);
		expect(container.querySelector("nav")).toBeNull();
	});
});

describe("a section", () => {
	beforeEach(() => {
		localStorage.clear();
	});

	it("is open, and folds and unfolds from its header button", () => {
		render(
			<Section id="notes" page="feature/29" title="Notes">
				<p>the notes</p>
			</Section>,
		);
		const header = screen.getByRole("button", { name: "Notes" });
		expect(header.getAttribute("aria-expanded")).toBe("true");
		expect(screen.getByText("the notes")).toBeTruthy();
		fireEvent.click(header);
		expect(header.getAttribute("aria-expanded")).toBe("false");
		expect(screen.queryByText("the notes")).toBeNull();
		fireEvent.click(header);
		expect(screen.getByText("the notes")).toBeTruthy();
	});

	it("is folded again when the page is drawn again, as it was left", () => {
		const first = render(
			<Section id="notes" page="feature/29" title="Notes">
				<p>the notes</p>
			</Section>,
		);
		fireEvent.click(screen.getByRole("button", { name: "Notes" }));
		first.unmount();
		render(
			<Section id="notes" page="feature/29" title="Notes">
				<p>the notes</p>
			</Section>,
		);
		expect(screen.queryByText("the notes")).toBeNull();
		expect(screen.getByRole("button", { name: "Notes" }).getAttribute("aria-expanded")).toBe(
			"false",
		);
	});

	it("is a section with its own id and label, and keeps its header's actions", () => {
		render(
			<Section
				actions={<button type="button">Edit</button>}
				id="spec"
				page="feature/29"
				title="Spec"
			>
				<p>the spec</p>
			</Section>,
		);
		const region = screen.getByRole("region", { name: "Spec" });
		expect(region.id).toBe("spec");
		expect(screen.getByRole("button", { name: "Edit" })).toBeTruthy();
		// (The Edit action is not inside the folding button: one button cannot hold another.)
		expect(
			screen.getByRole("button", { name: "Edit" }).closest("button[aria-expanded]"),
		).toBeNull();
	});
});
