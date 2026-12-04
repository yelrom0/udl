import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { TagChip, TagChips } from "./tagChip";

describe("<TagChip>", () => {
	it("shows the tag, and links to the search for it", () => {
		render(<TagChip tag="bug" />);

		const chip = screen.getByTitle("Every task tagged bug");
		expect(chip.textContent).toBe("bug");
		expect(chip.getAttribute("href")).toBe("/ui/p/orch/search?q=tag%3Abug");
	});

	it("encodes a tag with a dash as it is", () => {
		render(<TagChip tag="good-first" />);

		expect(screen.getByTitle("Every task tagged good-first").getAttribute("href")).toBe(
			"/ui/p/orch/search?q=tag%3Agood-first",
		);
	});
});

describe("<TagChips>", () => {
	it("draws one chip per tag, in the order it has them", () => {
		render(<TagChips tags={["bug", "docs"]} />);

		expect(screen.getAllByTitle(/Every task tagged/).map((one) => one.textContent)).toEqual([
			"bug",
			"docs",
		]);
	});

	it("draws nothing at all for a task with no tags", () => {
		const { container } = render(<TagChips tags={[]} />);

		expect(container.innerHTML).toBe("");
	});
});
