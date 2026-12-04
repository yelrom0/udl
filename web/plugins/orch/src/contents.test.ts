import { describe, expect, it } from "vitest";
import { slugOf } from "./contents";
import { markdownOf, specHeadings } from "./markdown";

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
		expect(specHeadings(spec)).toEqual([
			{ id: "spec-what-it-does", label: "What it does" },
			{ id: "spec-how-it-does-it", label: "How it does it" },
		]);
	});

	it("are numbered when two share a text, so no two anchors collide", () => {
		const spec = ["### The same", "", "### The same"].join("\n");
		expect(specHeadings(spec)).toEqual([
			{ id: "spec-the-same", label: "The same" },
			{ id: "spec-the-same-2", label: "The same" },
		]);
	});

	it("are what the page draws, so a link is never dangling: a link in a heading, its text", () => {
		const spec = "### See [the spec](https://example.com/x)";
		const headings = specHeadings(spec);
		expect(headings).toEqual([{ id: "spec-see-the-spec", label: "See the spec" }]);
		// (The drawn spec has exactly that id, and nothing else in the list.)
		const drawn = new DOMParser().parseFromString(markdownOf(spec, "spec"), "text/html");
		expect(
			Array.from(drawn.querySelectorAll("h3, h4, h5, h6")).map((one) => one.getAttribute("id")),
		).toEqual(headings.map((one) => one.id));
	});

	it("are not read out of a code fence, and a fence does not shift the numbering", () => {
		const spec = ["### One", "", "```", "### Not a heading", "```", "", "### Two"].join("\n");
		expect(specHeadings(spec)).toEqual([
			{ id: "spec-one", label: "One" },
			{ id: "spec-two", label: "Two" },
		]);
	});

	it("ignore a heading with nothing to say, and read a CRLF spec as a plain one", () => {
		expect(specHeadings(["###   ", "#tag", "### ok"].join("\n"))).toEqual([
			{ id: "spec-ok", label: "ok" },
		]);
		expect(specHeadings("### ok\r\n\r\ntext\r\n")).toEqual([{ id: "spec-ok", label: "ok" }]);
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
