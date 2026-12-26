import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Markdown } from "./markdown";

/** Give the browser a clipboard (or none), as the page has. */
function clipboard(value: unknown): void {
	Object.defineProperty(navigator, "clipboard", { value, configurable: true });
}

afterEach(() => {
	clipboard(undefined);
});

describe("<Markdown>", () => {
	it("draws headings, lists and code", () => {
		render(<Markdown text={"# Inbox\n\n- one\n- two\n\n`29.2`"} />);

		expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Inbox");
		expect(screen.getAllByRole("listitem")).toHaveLength(2);
		expect(screen.getByText("29.2").tagName).toBe("CODE");
	});

	it("opens its links in a new tab, safely", () => {
		render(<Markdown text={"[#78](https://github.com/yelrom0/udl/pull/78)"} />);

		const link = screen.getByRole("link", { name: "#78" });
		expect(link.getAttribute("href")).toBe("https://github.com/yelrom0/udl/pull/78");
		expect(link.getAttribute("target")).toBe("_blank");
		expect(link.getAttribute("rel")).toBe("noopener noreferrer");
	});

	it("sanitises what an agent wrote: no script, no handler, no inline style", () => {
		render(
			<Markdown
				text={
					'<script>alert(1)</script><img src="x" onerror="alert(2)"><p style="color:red">hi</p>'
				}
			/>,
		);

		expect(document.querySelector("script")).toBeNull();
		expect(document.querySelector("img")?.getAttribute("onerror")).toBeNull();
		expect(document.querySelector("p")?.getAttribute("style")).toBeNull();
	});

	it("copies a code block, says Copied for a moment to the eye and a screen reader", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```\nudl --help\nudl status\n```"} />);

		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("udl --help\nudl status\n");
		});
		expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy();
		expect(screen.getByRole("status").textContent).toBe("Copied");
		await waitFor(
			() => {
				expect(screen.getByRole("button", { name: "Copy code block" })).toBeTruthy();
			},
			{ timeout: 4000 },
		);
		expect(screen.getByRole("status").textContent).toBe("");
	});

	it("draws no copy button without clipboard access, and keeps the code", () => {
		clipboard(undefined);
		render(<Markdown text={"```\nudl --help\n```"} />);

		expect(screen.queryByRole("button")).toBeNull();
		expect(screen.getByText("udl --help").tagName).toBe("CODE");
	});

	it("lets a long command scroll inside its block, not the page", () => {
		render(<Markdown text={`\`\`\`\n${"x".repeat(400)}\n\`\`\``} />);

		const pre = screen.getByText("x".repeat(400)).closest("pre");
		expect(pre?.className).toContain("overflow-x-auto");
	});

	it("gives each block in a numbered list its own button and keeps the list whole", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(
			<Markdown
				text={[
					"1. Run this:",
					"",
					"   ```",
					"   first",
					"   ```",
					"",
					"2. Then this:",
					"",
					"   ```",
					"   second",
					"   ```",
				].join("\n")}
			/>,
		);

		expect(screen.getAllByRole("listitem")).toHaveLength(2);
		const blocks = screen.getAllByRole("button", { name: "Copy code block" });
		const first = blocks[0];
		const second = blocks[1];
		if (first === undefined || second === undefined) {
			throw new Error("both code blocks have a copy button");
		}
		fireEvent.click(first);
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("first\n");
		});
		expect(first.getAttribute("aria-label")).toBe("Copied");
		expect(second.getAttribute("aria-label")).toBe("Copy code block");
		fireEvent.click(second);
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("second\n");
		});
		expect(second.getAttribute("aria-label")).toBe("Copied");
	});

	it("gives a code block in a quote its button too", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"> Note:\n>\n> ```\n> quoted\n> ```"} />);

		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("quoted\n");
		});
	});
});
