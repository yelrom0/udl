import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Logo } from "./Logo";

describe("Logo", () => {
	it("draws the letters in the text's colour with the accessible name udl", () => {
		render(<Logo />);

		const logo = screen.getByRole("img", { name: "udl" });
		expect(logo.tagName.toLowerCase()).toBe("svg");
		expect(logo.getAttribute("aria-label")).toBe("udl");
		expect(logo.textContent).toBe("");
		expect(logo.querySelector("path")?.getAttribute("fill")).toBe("currentColor");
		expect(logo.getAttribute("class")).toContain("mb-2");
	});
});
