import { describe, expect, it } from "vitest";
import { slugOf, specEntries } from "./contents";
import { markdownOf } from "./markdown";

describe("a spec's headings", () => {
	it("are its ### and deeper, with the anchors the drawn spec gives them", () => {
		const spec = [
			"## What it is",
			"",
			"### What it does",
			"",
			"text",
			"",
			"#### How it does it",
			"",
			"## Not a section",
		].join("\n");
		expect(specEntries(spec)).toEqual([
			{ id: "spec-what-it-does", label: "What it does" },
			{ id: "spec-how-it-does-it", label: "How it does it" },
		]);
	});

	it("are numbered when two share a text, so no two anchors collide", () => {
		const spec = ["### The same", "", "### The same"].join("\n");
		expect(specEntries(spec)).toEqual([
			{ id: "spec-the-same", label: "The same" },
			{ id: "spec-the-same-2", label: "The same" },
		]);
	});

	it("ignore a heading with nothing to say, and a line that only starts with a hash", () => {
		expect(specEntries(["###   ", "#tag", "### ok"].join("\n"))).toEqual([
			{ id: "spec-ok", label: "ok" },
		]);
	});

	it("are anchored in the drawn spec only where it is asked to be", () => {
		const spec = "### What it does\n\n#### How it does it";
		const drawn = markdownOf(spec, "spec");
		expect(drawn).toContain('id="spec-what-it-does"');
		expect(drawn).toContain('id="spec-how-it-does-it"');
		// (A note or a thread, drawn with no prefix, carries no anchors that could collide.)
		expect(markdownOf(spec)).not.toContain("id=");
	});

	it("take a text that is punctuation alone to no anchor at all", () => {
		expect(slugOf("What it does!")).toBe("what-it-does");
		expect(slugOf("—")).toBe("");
		expect(slugOf("Über die Größe")).toBe("über-die-größe");
	});
});
