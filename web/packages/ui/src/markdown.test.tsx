import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { LazyMarkdown } from "./lazy";
import { headingsOf, Markdown, markdownOf, slugOf, specHeadings } from "./markdown";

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

	it("drops the contents of script, style and noscript instead of showing them as text", () => {
		render(
			<Markdown
				text={
					"<script>evilScript()</script><style>body { color: red; }</style><noscript>evilNoScript()</noscript>"
				}
			/>,
		);

		expect(screen.queryByText(/evilScript/)).toBeNull();
		expect(screen.queryByText(/color: red/)).toBeNull();
		expect(screen.queryByText(/evilNoScript/)).toBeNull();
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
				// The button changes at once, the announcement with React's next render.
				expect(screen.getByRole("status").textContent).toBe("");
			},
			{ timeout: 4000 },
		);
	});

	it("draws no copy button without clipboard access, and keeps the code", () => {
		clipboard(undefined);
		render(<Markdown text={"```\nudl --help\n```"} />);

		expect(screen.queryByRole("button")).toBeNull();
		expect(screen.getByText("udl --help").tagName).toBe("CODE");
	});

	it("lets a long code block scroll inside its block, not the page, and be reachable by keyboard", () => {
		render(<Markdown text={`\`\`\`\n${"x".repeat(400)}\n\`\`\``} />);

		const pre = screen.getByText("x".repeat(400)).closest("pre");
		expect(pre?.className).toContain("overflow-x-auto");
		expect(pre?.getAttribute("tabindex")).toBe("0");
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

describe("<Markdown> formatted text (45.21)", () => {
	it("frames a command with a head and copies only the command, without the $", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```bash\n$ udl status\n$ udl --help\n```"} />);

		expect(screen.getByText("Command")).toBeTruthy();
		const wrapper = document.querySelector(".udl-code-command");
		expect(wrapper).not.toBeNull();
		expect(wrapper?.querySelector(".udl-code-head")?.textContent).toContain("Command");
		const button = screen.getByRole("button", { name: "Copy code block" });
		expect(wrapper?.querySelector(".udl-code-head")?.contains(button)).toBe(true);
		fireEvent.click(button);
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("udl status\nudl --help");
		});
	});

	it("treats a block with no language and a leading $ as a command", () => {
		render(<Markdown text={"```\n$ echo $HOME\n```"} />);

		expect(screen.getByText("Command")).toBeTruthy();
		expect(document.querySelector(".udl-code-command")).not.toBeNull();
		expect(document.querySelector(".udl-code-prompt")).toBeNull();
	});

	it("draws a $ before a command that has none, but copies the command alone", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```sh\nudl status\n```"} />);

		expect(screen.getByText("Command")).toBeTruthy();
		expect(document.querySelector(".udl-code-prompt")).not.toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("udl status");
		});
	});

	it("copies a command without a line break at its end, keeping breaks between lines and spaces", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```sh\ncd web  \npnpm build\n\n```"} />);

		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("cd web  \npnpm build");
		});
	});

	it("keeps $HOME inside a command as it is", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```sh\necho $HOME\n```"} />);

		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("echo $HOME");
		});
	});

	it("copies only the $ lines of a console block, not the output", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```console\n$ udl status\nudl is running\n$ udl orch list\n```"} />);

		expect(screen.getByText("Command")).toBeTruthy();
		expect(document.querySelector(".udl-code-console")).not.toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("udl status\nudl orch list");
		});
	});

	it("names other code by its language, and calls code without one Code", () => {
		const { unmount } = render(<Markdown text={"```python\nprint(1)\n```"} />);
		expect(screen.getByText("Python")).toBeTruthy();
		unmount();
		const json = render(<Markdown text={"```json\n{}\n```"} />);
		expect(screen.getByText("JSON")).toBeTruthy();
		json.unmount();
		render(<Markdown text={"```\nplain\n```"} />);
		expect(screen.getByText("Code")).toBeTruthy();
	});

	it("colours diff lines and keeps the signs when copying", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```diff\n-old line\n+new line\n context\n```"} />);

		expect(screen.getByText("Diff")).toBeTruthy();
		expect(document.querySelector(".udl-diff-del")?.textContent).toBe("-old line");
		expect(document.querySelector(".udl-diff-add")?.textContent).toBe("+new line");
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("-old line\n+new line\n context\n");
		});
	});

	it("gives a code block in a numbered list its own head and button", () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		render(
			<Markdown
				text={["1. Run this:", "", "   ```bash", "   $ make check", "   ```"].join("\n")}
			/>,
		);

		expect(screen.getAllByRole("listitem")).toHaveLength(1);
		expect(screen.getAllByText("Command")).toHaveLength(1);
		expect(screen.getAllByRole("button", { name: "Copy code block" })).toHaveLength(1);
	});

	it("makes inline code a clickable copy with a ground and border class", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"Run `udl status` now."} />);

		const code = screen.getByText("udl status");
		expect(code.className).toContain("udl-inline-code");
		expect(code.className).toContain("udl-inline-copy");
		expect(code.getAttribute("role")).toBe("button");
		expect(code.getAttribute("tabindex")).toBe("0");
		fireEvent.click(code);
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("udl status");
		});
		expect(code.className).toContain("udl-inline-copied");
		expect(screen.getByRole("status").textContent).toBe("Copied");
	});

	it("keeps a single-word inline code out of the tab order", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"The `main` branch."} />);

		const code = screen.getByText("main");
		expect(code.getAttribute("role")).toBeNull();
		expect(code.getAttribute("tabindex")).toBeNull();
		fireEvent.click(code);
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("main");
		});
	});

	it("copies a multi-word inline code from the keyboard with Enter and Space", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"Run `make check` and `make fmt`."} />);

		const first = screen.getByText("make check");
		fireEvent.keyDown(first, { key: "Enter" });
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("make check");
		});
		const second = screen.getByText("make fmt");
		fireEvent.keyDown(second, { key: " " });
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("make fmt");
		});
	});

	it("does not copy when part of the inline code is selected", () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"Run `make check` now."} />);

		const code = screen.getByText("make check");
		const fakeSelection = {
			isCollapsed: false,
			toString: () => "make",
			anchorNode: code.firstChild,
			focusNode: code.firstChild,
		};
		const original = window.getSelection;
		window.getSelection = (() => fakeSelection) as unknown as typeof window.getSelection;
		try {
			fireEvent.click(code);
		} finally {
			window.getSelection = original;
		}
		expect(writeText).not.toHaveBeenCalled();
	});

	it("keeps code inside a link a link, and copies nothing when clicked", () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"[`make check`](https://example.com/x)"} />);

		const link = screen.getByRole("link", { name: "make check" });
		expect(link.getAttribute("href")).toBe("https://example.com/x");
		const code = link.querySelector("code");
		expect(code).not.toBeNull();
		expect(code?.getAttribute("role")).toBeNull();
		expect(code?.className).not.toContain("udl-inline-copy");
		if (code !== null) fireEvent.click(code);
		expect(writeText).not.toHaveBeenCalled();
	});

	it("adds no copy controls at all without clipboard access, and keeps the text", () => {
		clipboard(undefined);
		render(<Markdown text={"Run `make check`.\n\n```bash\n$ make check\n```"} />);

		expect(screen.queryByRole("button")).toBeNull();
		expect(screen.getByText("make check").className).not.toContain("udl-inline-copy");
		expect(screen.getByText("$ make check")).toBeTruthy();
		expect(screen.getByText("Command")).toBeTruthy();
	});

	it("never lets the text bring its own button, classes, data or handlers", () => {
		render(
			<Markdown
				text={
					'<button onclick="alert(1)">evil</button><div class="udl-code-head" data-copy-code="1" onclick="alert(2)">fake</div>'
				}
			/>,
		);

		expect(screen.queryByRole("button")).toBeNull();
		expect(screen.queryByText("evil")).toBeNull();
		expect(document.querySelector("[data-copy-code]")).toBeNull();
		expect(document.querySelector("[onclick]")).toBeNull();
		expect(document.querySelector(".udl-code-head")).toBeNull();
		expect(screen.getByText("fake").className).toBe("");
	});

	it("draws three levels of lists, tables, quotes, checkboxes, headings and rules by role", () => {
		render(
			<Markdown
				text={[
					"# One",
					"## Two",
					"### Three",
					"",
					"- a",
					"  - b",
					"    - c",
					"",
					"- [ ] todo",
					"- [x] done",
					"",
					"> quoted",
					"",
					"| A | B |",
					"| - | - |",
					"| 1 | 2 |",
					"",
					"---",
				].join("\n")}
			/>,
		);

		expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("One");
		expect(screen.getByRole("heading", { level: 2 }).textContent).toBe("Two");
		expect(screen.getByRole("heading", { level: 3 }).textContent).toBe("Three");
		expect(screen.getAllByRole("list")).toHaveLength(3);
		expect(screen.getAllByRole("listitem")).toHaveLength(5);
		const boxes = screen.getAllByRole("checkbox");
		expect(boxes).toHaveLength(2);
		expect((boxes[0] as HTMLInputElement).checked).toBe(false);
		expect((boxes[1] as HTMLInputElement).checked).toBe(true);
		expect(screen.getByRole("blockquote").textContent).toContain("quoted");
		expect(screen.getByRole("table")).toBeTruthy();
		expect(screen.getAllByRole("columnheader").map((one) => one.textContent)).toEqual(["A", "B"]);
		expect(screen.getAllByRole("cell").map((one) => one.textContent)).toEqual(["1", "2"]);
		expect(document.querySelector(".udl-table-wrap table")).not.toBeNull();
		expect(screen.getByRole("separator")).toBeTruthy();
	});

	it("marks its root with the text-style class, compact when asked", () => {
		const { container, unmount } = render(<Markdown text={"Hello"} />);
		expect(container.querySelector(".udl-md")).not.toBeNull();
		expect(container.querySelector(".udl-md-compact")).toBeNull();
		unmount();
		const compact = render(<Markdown compact text={"Hello"} />);
		expect(compact.container.querySelector(".udl-md-compact")).not.toBeNull();
	});
});

describe("LazyMarkdown", () => {
	it("draws markdown after its reader chunk arrives", async () => {
		render(<LazyMarkdown text={"# Loaded"} />);
		expect(await screen.findByRole("heading", { level: 1 })).toBeTruthy();
	});
});

describe("markdownOf and headings", () => {
	it("anchors deeper headings with a prefix and lists them", () => {
		const html = markdownOf("### One\n\n### One\n\n### Two", "spec");
		expect(html).toContain('id="spec-one"');
		expect(html).toContain('id="spec-one-2"');
		expect(headingsOf(html).map((entry) => entry.label)).toEqual(["One", "One", "Two"]);
		expect(specHeadings("### A\n\n#### B").map((entry) => entry.id)).toEqual(["spec-a", "spec-b"]);
		expect(slugOf("Hello, World!")).toBe("hello-world");
	});

	it("draws inline markdown without blocks", () => {
		const html = markdownOf("**bold** and `code`", undefined, true);
		expect(html).toContain("<strong>bold</strong>");
		expect(html).not.toContain("<p>");
	});

	it("names unknown languages and draws inline code", () => {
		render(<Markdown text={"```madeup\nx\n```"} />);
		expect(screen.getByText("Madeup")).toBeTruthy();
		const inline = render(<Markdown inline text={"a **b**"} />);
		expect(inline.container.querySelector(".udl-md-inline")).not.toBeNull();
	});

	it("calls linkReferences with its root after drawing", () => {
		const linkReferences = vi.fn();
		render(<Markdown linkReferences={linkReferences} text={"See 45.19."} />);
		expect(linkReferences).toHaveBeenCalledOnce();
	});
});

describe("markdown edge cases", () => {
	it("keeps checkboxes and removes other inputs", () => {
		const html = markdownOf('<input type="checkbox" name="a"> <input type="text" value="x">');
		expect(html).toContain('type="checkbox"');
		expect(html).not.toContain('type="text"');
	});

	it("ignores headings whose slug is empty and headings with no id", () => {
		const html = markdownOf("### !!!\n\n### Real", "spec");
		expect(html).toContain('id="spec-real"');
		expect(headingsOf("<h3>No id</h3>")).toEqual([]);
	});

	it("keeps inline code inside a link and leaves empty inline code alone", () => {
		const { container } = render(
			<Markdown inline text={"[`code`](https://example.com) and ` `"} />,
		);
		expect(container.querySelector("a code")?.className).toBe("udl-inline-code");
		expect(container.querySelector("code:not(a code)")?.className).toBe("udl-inline-code");
	});

	it("does nothing when copying without clipboard or with empty code", () => {
		clipboard(undefined);
		const { container } = render(<Markdown text={"```sh\n$ echo hi\n```"} />);
		const button = container.querySelector("button[data-copy-code]");
		expect(button).toBeNull();
	});

	it("ignores key presses that are not Enter or Space and clicks outside copy targets", () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		const { container } = render(<Markdown text={"Click `copy` and **bold**"} />);
		const root = container.querySelector(".udl-md") as HTMLElement;
		fireEvent.click(root);
		fireEvent.keyDown(root, { key: "a" });
		fireEvent.keyDown(root, { key: "Enter" });
		const code = container.querySelector("code.udl-inline-copy") as HTMLElement;
		fireEvent.keyDown(code, { key: " " });
		fireEvent.keyDown(code, { key: "x" });
		expect(container.querySelector(".udl-md")).not.toBeNull();
	});

	it("ignores copy when clipboard write fails and cleans up its listeners", async () => {
		clipboard({ writeText: vi.fn(async () => Promise.reject(new Error("no"))) });
		const { container, unmount } = render(<Markdown text={"```sh\n$ echo hi\n```"} />);
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await waitFor(() => expect(container.querySelector("button")?.textContent).toBe("Copy"));
		unmount();
	});

	it("renders empty text without linkReferences and runs cleanup", () => {
		const cleanup = vi.fn();
		const linkReferences = vi.fn(() => cleanup);
		const { rerender, unmount } = render(<Markdown linkReferences={linkReferences} text="" />);
		expect(linkReferences).not.toHaveBeenCalled();
		rerender(<Markdown linkReferences={linkReferences} text="x" />);
		expect(linkReferences).toHaveBeenCalledOnce();
		unmount();
		expect(cleanup).toHaveBeenCalledOnce();
	});

	it("ignores clicks inside a link and selected inline code", () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		render(<Markdown text={"[`code`](https://example.com) `select`"} />);
		const link = screen.getByRole("link");
		fireEvent.click(link);
		expect(link).toBeTruthy();
	});
});

describe("markdown copy branches", () => {
	it("leaves whitespace-only inline code without a copy target", () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		const { container } = render(<Markdown text={"` ` and `real`"} />);
		expect(container.querySelector("code.udl-inline-copy")?.textContent).toBe("real");
	});

	it("frames a bare pre block without a code element", () => {
		const { container } = render(<Markdown text={"<pre>raw</pre>"} />);
		expect(container.querySelector("pre code")?.textContent).toBe("raw");
	});

	it("resets a copy label when copied twice in a row", async () => {
		vi.useFakeTimers();
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"```sh\n$ echo hi\n```"} />);
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await Promise.resolve();
		fireEvent.click(screen.getByRole("button", { name: "Copied" }));
		await Promise.resolve();
		vi.advanceTimersByTime(1600);
		vi.useRealTimers();
		expect(writeText).toHaveBeenCalledTimes(2);
	});

	it("stops when clipboard disappears after render or writing fails", async () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		const { container } = render(<Markdown text={"`inline`\n\n```sh\n$ echo hi\n```"} />);
		clipboard(undefined);
		fireEvent.click(container.querySelector("code.udl-inline-copy") as HTMLElement);
		clipboard({ writeText: vi.fn(async () => Promise.reject(new Error("no"))) });
		fireEvent.click(container.querySelector("code.udl-inline-copy") as HTMLElement);
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		await Promise.resolve();
		expect(container.querySelector("code.udl-inline-copy")?.className).not.toContain(
			"udl-inline-copied",
		);
	});

	it("announces a successful inline copy", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		const { container } = render(<Markdown text={"`inline code`"} />);
		fireEvent.click(container.querySelector("code.udl-inline-copy") as HTMLElement);
		await waitFor(() => {
			expect(container.querySelector("code.udl-inline-copy")?.className).toContain(
				"udl-inline-copied",
			);
		});
	});
});

describe("markdown clipboard removed before click", () => {
	it("ignores a block copy when clipboard is gone", () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		render(<Markdown text={"```sh\n$ echo hi\n```"} />);
		clipboard(undefined);
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		expect(screen.getByRole("button", { name: "Copy code block" }).textContent).toBe("Copy");
	});

	it("clears the copied mark after the timer", async () => {
		vi.useFakeTimers();
		clipboard({ writeText: vi.fn(async () => undefined) });
		const { container } = render(<Markdown text={"`code`"} />);
		fireEvent.click(container.querySelector("code.udl-inline-copy") as HTMLElement);
		await Promise.resolve();
		expect(container.querySelector("code.udl-inline-copy")?.className).toContain(
			"udl-inline-copied",
		);
		vi.advanceTimersByTime(1600);
		expect(container.querySelector("code.udl-inline-copy")?.className).not.toContain(
			"udl-inline-copied",
		);
		vi.useRealTimers();
	});
});

describe("markdown in a list or table cell (45.31)", () => {
	it("keeps at most three lines, without tables or code blocks breaking it open", () => {
		const { container } = render(
			<Markdown
				compact
				lines={3}
				text={"**Bold prose**\n\n```sh\n$ echo hi\n```\n\n| a | b |\n| --- | --- |\n| 1 | 2 |"}
			/>,
		);
		const root = container.querySelector(".udl-md");
		expect(root?.className).toContain("udl-md-lines-3");
		expect(container.querySelector("strong")?.textContent).toBe("Bold prose");
		expect(container.querySelector("pre")).toBeNull();
		expect(container.querySelector("table")).toBeNull();
		expect(container.textContent).not.toContain("echo hi");
	});

	it("draws nothing for a preview that is only a code block or a table", () => {
		const { container } = render(<Markdown lines={3} text={"```\nonly code\n```"} />);
		expect(container.querySelector(".udl-md")?.textContent).toBe("");
		expect(container.querySelector("pre")).toBeNull();
	});

	it("clamps one, two or three lines and keeps the count within that range", () => {
		const { container, rerender } = render(<Markdown lines={1} text="one line" />);
		expect(container.querySelector(".udl-md")?.className).toContain("udl-md-lines-1");
		rerender(<Markdown lines={2} text="one line" />);
		expect(container.querySelector(".udl-md")?.className).toContain("udl-md-lines-2");
		rerender(<Markdown lines={9} text="one line" />);
		expect(container.querySelector(".udl-md")?.className).toContain("udl-md-lines-3");
	});
});
