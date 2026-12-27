import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Markdown } from "./markdown";
import { fakeCtx } from "./testing/fake";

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

	it("names an unknown language by its first letter in capitals and frames a pre without code", () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		render(<Markdown text={"```ocaml\nlet x = 1\n```\n\n<pre>plain pre</pre>\n\n<code></code>"} />);
		expect(screen.getByText("Ocaml")).toBeTruthy();
		expect(screen.getByText("plain pre")).toBeTruthy();
		expect(screen.getAllByRole("button", { name: "Copy code block" })).toHaveLength(2);
		expect(document.querySelector(".udl-inline-copy")).toBeNull();
	});

	it("removes inputs that are not checkboxes", () => {
		render(<Markdown text={'<input type="text" value="secret"><input type="checkbox" checked>'} />);
		expect(screen.queryByRole("textbox")).toBeNull();
		expect(screen.getAllByRole("checkbox")).toHaveLength(1);
	});

	it("does not copy when the selection has no text", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"Run `make check` now."} />);
		const code = screen.getByText("make check");
		const original = window.getSelection;
		window.getSelection = (() => ({
			isCollapsed: false,
			toString: () => "",
			anchorNode: code.firstChild,
			focusNode: code.firstChild,
		})) as unknown as typeof window.getSelection;
		try {
			fireEvent.click(code);
		} finally {
			window.getSelection = original;
		}
		await waitFor(() => {
			expect(writeText).toHaveBeenCalledWith("make check");
		});
	});

	it("copies twice before the first reset clears its timer", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"Run `make check` now."} />);
		const code = screen.getByText("make check");
		fireEvent.click(code);
		await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
		fireEvent.click(code);
		await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
	});

	it("does nothing when the clipboard goes away after the page is drawn", () => {
		clipboard({ writeText: vi.fn(async () => undefined) });
		render(<Markdown text={"Run `make check`.\n\n```bash\n$ make check\n```"} />);
		clipboard(undefined);
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		fireEvent.click(screen.getByText("make check"));
		expect(screen.queryByText("Copied")).toBeNull();
	});

	it("keeps quiet when copying is refused", async () => {
		const writeText = vi.fn(async () => {
			throw new Error("not allowed");
		});
		clipboard({ writeText });
		render(<Markdown text={"Run `make check`.\n\n```bash\n$ make check\n```"} />);
		fireEvent.click(screen.getByRole("button", { name: "Copy code block" }));
		fireEvent.click(screen.getByText("make check"));
		await waitFor(() => expect(writeText).toHaveBeenCalledTimes(2));
		expect(screen.getByRole("button", { name: "Copy code block" })).toBeTruthy();
		expect(document.querySelector(".udl-inline-copied")).toBeNull();
	});

	it("ignores clicks and keys on things that are not copy controls", () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		const { container } = render(<Markdown text={"Hello `make check`"} />);
		const code = screen.getByText("make check");
		fireEvent.keyDown(code, { key: "a" });
		const root = container.querySelector(".udl-md");
		expect(root).not.toBeNull();
		if (root !== null) {
			fireEvent.keyDown(root, { key: "Enter" });
		}
		const text = code.firstChild;
		expect(text).not.toBeNull();
		text?.dispatchEvent(new MouseEvent("click", { bubbles: true }));
		text?.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
		const stray = document.createElement("button");
		stray.setAttribute("data-copy-code", "1");
		root?.appendChild(stray);
		fireEvent.click(stray);
		expect(writeText).not.toHaveBeenCalled();
	});

	it("clears the inline copied mark after a moment", async () => {
		const writeText = vi.fn(async () => undefined);
		clipboard({ writeText });
		render(<Markdown text={"Run `make check` now."} />);
		const code = screen.getByText("make check");
		fireEvent.click(code);
		await waitFor(() => expect(code.classList.contains("udl-inline-copied")).toBe(true));
		await waitFor(() => expect(code.classList.contains("udl-inline-copied")).toBe(false), {
			timeout: 3000,
		});
	});
});

describe("<Markdown> references (45.22)", () => {
	const task = {
		ref: "45.19",
		kind: "task",
		key: "45.19",
		title: "Progress words",
		state: "done",
		url: "udl:task/udl/45.19",
		project: "udl",
		summary: "A summary",
	};

	function answering(): ReturnType<typeof fakeCtx> {
		return fakeCtx((name) =>
			name === "orch_references"
				? {
						project: "udl",
						refs: [
							task,
							{
								ref: "https://github.com/acme/widgets/pull/7",
								kind: "pull",
								key: "7",
								title: "Add a widget",
								state: "open",
								url: "https://github.com/acme/widgets/pull/7",
							},
						],
					}
				: {},
		);
	}

	it("links a reference only after udl answers, with the project in a udl link", async () => {
		const fake = answering();
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);

		expect(screen.queryByRole("link", { name: "45.19" })).toBeNull();
		expect(screen.getByText("See 45.19.")).toBeTruthy();
		const link = await screen.findByRole("link", { name: "45.19" });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/45.19");
		expect(link.getAttribute("target")).toBeNull();
	});

	it("opens a GitHub link in a new tab, safely", async () => {
		const fake = answering();
		render(
			<Markdown
				ctx={fake.ctx}
				project="udl"
				text={"See https://github.com/acme/widgets/pull/7."}
			/>,
		);

		const link = await screen.findByRole("link", {
			name: "https://github.com/acme/widgets/pull/7",
		});
		expect(link.getAttribute("href")).toBe("https://github.com/acme/widgets/pull/7");
		expect(link.getAttribute("target")).toBe("_blank");
		expect(link.getAttribute("rel")).toBe("noopener noreferrer");
	});

	it("asks in one call for five texts drawn together", async () => {
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs.map((ref) => ({
					ref,
					kind: "task",
					key: String(ref),
					title: "",
					state: "open",
					url: `udl:task/udl/${String(ref)}`,
					project: "udl",
				})),
			};
		});
		render(
			["45.19", "45.20", "45.21", "45.22", "45.23"].map((ref) => (
				<Markdown ctx={fake.ctx} key={ref} project="udl" text={`See ${ref}.`} />
			)),
		);

		await waitFor(() => {
			expect(screen.getAllByRole("link")).toHaveLength(5);
		});
		const asked = fake.calls.filter((call) => call.name === "orch_references");
		expect(asked).toHaveLength(1);
		expect(asked[0]?.request.refs).toEqual(["45.19", "45.20", "45.21", "45.22", "45.23"]);
	});

	it("leaves the text as it is when the call fails", async () => {
		const fake = fakeCtx(() => {
			throw new Error("down");
		});
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);

		await new Promise((resolve) => setTimeout(resolve, 120));
		expect(screen.queryByRole("link")).toBeNull();
		expect(screen.getByText("See 45.19.")).toBeTruthy();
	});

	it("links whole inline code, but never a code block", async () => {
		const fake = answering();
		const { container } = render(
			<Markdown ctx={fake.ctx} project="udl" text={"`45.19` and\n\n```\n45.19\n```"} />,
		);

		const link = await screen.findByRole("link", { name: "45.19" });
		expect(link.querySelector("code")?.textContent).toBe("45.19");
		expect(container.querySelector("pre a")).toBeNull();
		expect(container.querySelector("pre")?.textContent).toContain("45.19");
	});

	it("keeps a known reference linked when the same text asks for a new one", async () => {
		const task20 = {
			...task,
			ref: "45.20",
			key: "45.20",
			title: "Other",
			url: "udl:task/udl/45.20",
		};
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs.map((ref) => (ref === "45.19" ? task : task20)),
			};
		});
		const first = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);
		await screen.findByRole("link", { name: "45.19" });
		first.unmount();
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19 and 45.20."} />);

		await screen.findByRole("link", { name: "45.20" });
		expect(screen.getByRole("link", { name: "45.19" })).toBeTruthy();
		const asked = fake.calls.filter((call) => call.name === "orch_references");
		expect(asked).toHaveLength(2);
		expect(asked[1]?.request.refs).toEqual(["45.20"]);
	});

	it("keeps a known reference linked when the next call fails", async () => {
		let calls = 0;
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			calls += 1;
			if (calls > 1) {
				throw new Error("down");
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return { project: "udl", refs: refs.map(() => task) };
		});
		const first = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);
		await screen.findByRole("link", { name: "45.19" });
		first.unmount();
		const second = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19 and 45.20."} />);

		await new Promise((resolve) => setTimeout(resolve, 120));
		expect(screen.getByRole("link", { name: "45.19" })).toBeTruthy();
		expect(screen.queryByRole("link", { name: "45.20" })).toBeNull();
		expect(second.container.textContent).toContain("45.20");
	});

	it("keeps a sanitised text sanitised while linking it", async () => {
		const fake = answering();
		const { container } = render(
			<Markdown
				ctx={fake.ctx}
				project="udl"
				text={'<script>alert(1)</script><img src="x" onerror="alert(2)"> See 45.19.'}
			/>,
		);

		await screen.findByRole("link", { name: "45.19" });
		expect(container.querySelector("script")).toBeNull();
		expect(container.querySelector("img")?.getAttribute("onerror")).toBeNull();
	});
});

describe("<Markdown> live references (45.30)", () => {
	it("asks again when its project changes and links a reference made after the text", async () => {
		let has = false;
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs
					.filter((ref) => ref === "45.40" && has)
					.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "New task",
						state: "open",
						url: `udl:task/udl/${String(ref)}`,
						project: "udl",
					})),
			};
		});
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.40."} />);
		await new Promise((resolve) => setTimeout(resolve, 120));
		expect(screen.queryByRole("link", { name: "45.40" })).toBeNull();
		has = true;
		fake.emitChange("orch_task", "project:udl");
		const link = await screen.findByRole("link", { name: "45.40" }, { timeout: 1500 });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/45.40");
	});

	it("does not ask again for another project's notice, and takes a changed title", async () => {
		let title = "Old title";
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs.map((ref) => ({
					ref,
					kind: "task",
					key: String(ref),
					title,
					state: "open",
					url: `udl:task/udl/${String(ref)}`,
					project: "udl",
				})),
			};
		});
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);
		const link = await screen.findByRole("link", { name: "45.19" });
		expect(link.getAttribute("title")).toBe("Old title");
		const calls = fake.calls.filter((call) => call.name === "orch_references").length;
		fake.emitChange("orch_task", "project:other");
		await new Promise((resolve) => setTimeout(resolve, 400));
		expect(fake.calls.filter((call) => call.name === "orch_references")).toHaveLength(calls);
		title = "New title";
		fake.emitChange("orch_task", "project:udl");
		await waitFor(
			() => {
				expect(screen.getByRole("link", { name: "45.19" }).getAttribute("title")).toBe("New title");
			},
			{ timeout: 1500 },
		);
	});

	it("waits while the tab is hidden and asks once when it becomes visible", async () => {
		let has = false;
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs
					.filter((ref) => ref === "45.41" && has)
					.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "Hidden tab task",
						state: "open",
						url: `udl:task/udl/${String(ref)}`,
						project: "udl",
					})),
			};
		});
		const original = Object.getOwnPropertyDescriptor(document, "visibilityState");
		Object.defineProperty(document, "visibilityState", {
			configurable: true,
			value: "hidden",
		});
		const removed = vi.spyOn(document, "removeEventListener");
		const view = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.41."} />);
		try {
			const calls = () => fake.calls.filter((call) => call.name === "orch_references").length;
			await new Promise((resolve) => setTimeout(resolve, 120));
			const before = calls();
			has = true;
			fake.emitChange("orch_task", "project:udl");
			fake.emitChange("orch_task", "project:udl");
			fake.emitChange("orch_task", "project:udl");
			await new Promise((resolve) => setTimeout(resolve, 400));
			expect(calls()).toBe(before);

			Object.defineProperty(document, "visibilityState", {
				configurable: true,
				value: "visible",
			});
			document.dispatchEvent(new Event("visibilitychange"));
			const link = await screen.findByRole("link", { name: "45.41" }, { timeout: 1500 });
			expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/45.41");
			expect(calls()).toBe(before + 1);

			document.dispatchEvent(new Event("visibilitychange"));
			await new Promise((resolve) => setTimeout(resolve, 400));
			expect(calls()).toBe(before + 1);

			Object.defineProperty(document, "visibilityState", {
				configurable: true,
				value: "hidden",
			});
			has = false;
			fake.emitChange("orch_task", "project:udl");
			const removesBefore = removed.mock.calls.filter(
				(call) => call[0] === "visibilitychange",
			).length;
			view.unmount();
			Object.defineProperty(document, "visibilityState", {
				configurable: true,
				value: "visible",
			});
			document.dispatchEvent(new Event("visibilitychange"));
			await new Promise((resolve) => setTimeout(resolve, 400));
			expect(calls()).toBe(before + 1);
			const removesAfter = removed.mock.calls.filter(
				(call) => call[0] === "visibilitychange",
			).length;
			expect(removesAfter).toBeGreaterThan(removesBefore);
		} finally {
			removed.mockRestore();
			if (original !== undefined) {
				Object.defineProperty(document, "visibilityState", original);
			}
		}
	});
});
