import DOMPurify from "dompurify";
import { marked } from "marked";
import { useEffect, useMemo, useRef, useState } from "react";
import "./markdown.css";

/** One heading a drawn text carries, for a page's contents list. */
export interface MarkdownEntry {
	readonly id: string;
	readonly label: string;
}

/** `text` as an anchor: lower case, its words joined by `-`, nothing that is not a word. */
export function slugOf(text: string): string {
	return text
		.toLowerCase()
		.replace(/[^\p{L}\p{N}]+/gu, "-")
		.replace(/^-+|-+$/g, "");
}

/** What `<Markdown>` is given: the text, as a spec, a note or a question's thread writes it. */
export interface MarkdownProps {
	readonly text: string;
	/** What its headings' anchors start with, when the page lists them (29.14); none by default. */
	readonly prefix?: string | undefined;
	/** Tighter spacing for a chat bubble or a comment (45.21). */
	readonly compact?: boolean | undefined;
	/** Inside a line of text: bold, code and links only, no blocks. */
	readonly inline?: boolean | undefined;
	/** In a list or a table cell: at most this many lines, cut softly, without tables or code
	 * blocks breaking the row open; the whole text has its own page (45.31). */
	readonly lines?: number | undefined;
	/** Wire links to references in the drawn text (45.22), returning a cleanup. */
	readonly linkReferences?: ((root: HTMLElement) => undefined | (() => void)) | undefined;
}

/** A list or table preview: prose only, without code blocks or tables breaking it open. */
function previewOf(text: string): string {
	const kept: string[] = [];
	let fence: string | null = null;
	for (const line of text.split(/\r?\n/)) {
		const opened = /^\s*(`{3,}|~{3,})/.exec(line);
		if (opened !== null) {
			fence = fence === null ? (opened[1] ?? "") : null;
			continue;
		}
		if (fence !== null) {
			continue;
		}
		if (/^\s*\|.*\|\s*$/.test(line) || /^\s*\|?\s*:?-{3,}/.test(line)) {
			continue;
		}
		kept.push(line);
	}
	const prose = kept.join("\n").trim();
	return prose === "" ? "…" : prose;
}

const COMMAND_LANGUAGES: ReadonlySet<string> = new Set(["sh", "bash", "zsh", "shell", "console"]);

const LANGUAGE_NAMES: Readonly<Record<string, string>> = {
	py: "Python",
	python: "Python",
	json: "JSON",
	diff: "Diff",
	js: "JavaScript",
	javascript: "JavaScript",
	ts: "TypeScript",
	typescript: "TypeScript",
	html: "HTML",
	css: "CSS",
	scss: "SCSS",
	yaml: "YAML",
	yml: "YAML",
	md: "Markdown",
	markdown: "Markdown",
	sql: "SQL",
	go: "Go",
	rs: "Rust",
	rust: "Rust",
	java: "Java",
	kotlin: "Kotlin",
	ruby: "Ruby",
	rb: "Ruby",
	c: "C",
	cpp: "C++",
	csharp: "C#",
	xml: "XML",
	toml: "TOML",
	ini: "INI",
	text: "Text",
	txt: "Text",
};

function labelFor(language: string): string {
	if (language === "") {
		return "Code";
	}
	const known = LANGUAGE_NAMES[language];
	if (known !== undefined) {
		return known;
	}
	return `${language.slice(0, 1).toUpperCase()}${language.slice(1)}`;
}

function languageOf(code: Element | null, pre: Element): string {
	const classes = `${code?.getAttribute("class") ?? ""} ${pre.getAttribute("class") ?? ""}`;
	const found = /(?:^|\s)language-([\w+#-]+)/.exec(classes);
	return (found?.[1] ?? "").toLowerCase();
}

function languageClass(code: Element): string | null {
	const classes = code.getAttribute("class") ?? "";
	const found = /(?:^|\s)(language-[\w+#-]+)/.exec(classes);
	return found?.[1] ?? null;
}

/**
 * The HTML after DOMPurify, with only our own attributes kept: raw text cannot bring a class,
 * an id, a data attribute or a handler that looks or acts like ours. Links open in a new tab,
 * safely, so a page an agent linked to cannot reach back through `window.opener` — and so the
 * reader keeps udl's page open behind it.
 */
function cleaned(html: string): string {
	const page = new DOMParser().parseFromString(html, "text/html");
	for (const element of Array.from(page.body.querySelectorAll("*"))) {
		if (["BUTTON", "FORM", "TEXTAREA", "SELECT", "OPTION"].includes(element.tagName)) {
			element.remove();
			continue;
		}
		const language = element.tagName === "CODE" ? languageClass(element) : null;
		for (const attribute of Array.from(element.attributes)) {
			const name = attribute.name.toLowerCase();
			if (
				name === "class" ||
				name === "style" ||
				name === "id" ||
				name.startsWith("data-") ||
				name.startsWith("on")
			) {
				element.removeAttribute(attribute.name);
			}
		}
		if (language !== null) {
			element.setAttribute("class", language);
		}
	}
	for (const link of page.body.querySelectorAll("a[href]")) {
		link.setAttribute("target", "_blank");
		link.setAttribute("rel", "noopener noreferrer");
	}
	for (const input of Array.from(page.body.querySelectorAll("input"))) {
		if (input.getAttribute("type")?.toLowerCase() !== "checkbox") {
			input.remove();
			continue;
		}
		input.setAttribute("disabled", "");
		input.removeAttribute("name");
		input.removeAttribute("value");
	}
	return page.body.innerHTML;
}

/**
 * `text` as HTML: parsed as markdown, sanitised, its links opened in a new tab. With a `prefix`
 * its `###` and deeper headings are anchored (`<prefix>-<slug>`), so a page's contents can link
 * to them (29.14); without one — a note, a thread — it carries no anchors to collide with.
 */
export function markdownOf(text: string, prefix?: string, inline = false): string {
	// (No inline styles: the shell's CSP forbids them, and a spec has no reason to carry one.)
	// (Strip `<noscript>` before DOMPurify: jsdom parses its inside as bare text, leaving
	// DOMPurify's FORBID_CONTENTS rule no element to drop.)
	const parsed = (
		inline ? marked.parseInline(text, { async: false }) : marked.parse(text, { async: false })
	).replace(/<noscript\b[^>]*>[\s\S]*?<\/noscript>/gi, "");
	const html = cleaned(
		DOMPurify.sanitize(parsed, {
			FORBID_ATTR: ["style"],
			FORBID_TAGS: ["button", "form", "textarea", "select", "option"],
			ADD_FORBID_CONTENTS: ["button", "form", "textarea", "select", "option"],
		}),
	);
	if (prefix === undefined) {
		return html;
	}
	const page = new DOMParser().parseFromString(html, "text/html");
	const seen = new Map<string, number>();
	for (const heading of page.querySelectorAll("h3, h4, h5, h6")) {
		const slug = slugOf(heading.textContent ?? "");
		if (slug === "") {
			continue;
		}
		const count = (seen.get(slug) ?? 0) + 1;
		seen.set(slug, count);
		heading.setAttribute("id", `${prefix}-${count === 1 ? slug : `${slug}-${String(count)}`}`);
	}
	return page.body.innerHTML;
}

/**
 * The headings a drawn spec carries, as a page's contents list them (29.14): read off the same
 * HTML the page draws, so a link can never point at an anchor the page does not have — `###` and
 * deeper, in order, each with the id `markdownOf` gave it.
 */
export function headingsOf(html: string): readonly MarkdownEntry[] {
	const page = new DOMParser().parseFromString(html, "text/html");
	const entries: MarkdownEntry[] = [];
	for (const heading of page.querySelectorAll("h3, h4, h5, h6")) {
		const id = heading.getAttribute("id");
		if (id === null || id === "") {
			continue;
		}
		entries.push({ id, label: heading.textContent ?? "" });
	}
	return entries;
}

/** A spec's headings, as its page's contents list them: one parse, drawn and listed alike. */
export function specHeadings(text: string): readonly MarkdownEntry[] {
	return headingsOf(markdownOf(text, "spec"));
}

/**
 * The text a code block's copy button gives: a command loses a leading `$ ` from every line
 * that has one, and a `console` block copies only its command lines (not the output). Every
 * other block copies exactly what is shown.
 */
function copyTextOf(text: string, command: boolean, consoleBlock: boolean): string {
	if (!command) {
		return text;
	}
	const lines = text.split("\n");
	const hasPrompt = lines.some((line) => line.startsWith("$ "));
	if (consoleBlock && hasPrompt) {
		const chosen = lines.filter((line) => line.startsWith("$ ")).map((line) => line.slice(2));
		return chosen.join("\n").replace(/\n+$/, "");
	}
	return lines
		.map((line) => (line.startsWith("$ ") ? line.slice(2) : line))
		.join("\n")
		.replace(/\n+$/, "");
}

/** Colour a diff's added and removed lines, keeping the signs in the text. */
function colourDiff(code: Element): void {
	const lines = (code.textContent ?? "").split("\n");
	const page = code.ownerDocument;
	code.replaceChildren();
	lines.forEach((line, index) => {
		if (line.startsWith("+") || line.startsWith("-")) {
			const span = page.createElement("span");
			span.className = line.startsWith("+") ? "udl-diff-add" : "udl-diff-del";
			span.textContent = line;
			code.appendChild(span);
		} else if (line !== "") {
			code.appendChild(page.createTextNode(line));
		}
		if (index < lines.length - 1) {
			code.appendChild(page.createTextNode("\n"));
		}
	});
}

/**
 * Add our own frame, head and copy controls around code blocks and inline code (45.20, 45.21),
 * at any depth, so a block inside a numbered step or a quote has one too. Everything added here
 * is our own markup, made after DOMPurify has run, never taken from the text's HTML.
 */
function enhanced(html: string, canCopy: boolean): string {
	const page = new DOMParser().parseFromString(html, "text/html");
	for (const claimed of page.body.querySelectorAll("[data-copy-code]")) {
		claimed.removeAttribute("data-copy-code");
	}
	for (const table of Array.from(page.body.querySelectorAll("table"))) {
		if (table.parentElement?.classList.contains("udl-table-wrap") === true) {
			continue;
		}
		const wrapper = page.createElement("div");
		wrapper.className = "udl-table-wrap";
		wrapper.tabIndex = 0;
		table.replaceWith(wrapper);
		wrapper.appendChild(table);
	}
	for (const code of Array.from(page.body.querySelectorAll("code"))) {
		if (code.closest("pre") !== null) {
			continue;
		}
		code.classList.add("udl-inline-code");
		const insideLink = code.closest("a") !== null;
		if (!canCopy || insideLink) {
			continue;
		}
		const text = code.textContent ?? "";
		if (text.trim() === "") {
			continue;
		}
		code.classList.add("udl-inline-copy");
		if (/\s/.test(text)) {
			code.setAttribute("role", "button");
			code.setAttribute("tabindex", "0");
		}
	}
	for (const pre of Array.from(page.body.querySelectorAll("pre"))) {
		let code = pre.querySelector("code");
		if (code === null) {
			code = page.createElement("code");
			code.textContent = pre.textContent ?? "";
			pre.replaceChildren(code);
		}
		const language = languageOf(code, pre);
		const text = code.textContent ?? "";
		const firstLine = text.split(/\r?\n/, 1)[0] ?? "";
		const command =
			COMMAND_LANGUAGES.has(language) || (language === "" && firstLine.startsWith("$ "));
		const consoleBlock = language === "console";
		const diff = language === "diff";

		const wrapper = page.createElement("div");
		wrapper.className = "udl-code";
		if (command) {
			wrapper.classList.add("udl-code-command");
		}
		if (consoleBlock) {
			wrapper.classList.add("udl-code-console");
		}
		if (command && !firstLine.startsWith("$ ")) {
			wrapper.classList.add("udl-code-prompt");
		}
		if (diff) {
			wrapper.classList.add("udl-code-diff");
		}
		const head = page.createElement("div");
		head.className = "udl-code-head";
		const title = page.createElement("span");
		title.className = "udl-code-title";
		title.textContent = command ? "Command" : labelFor(language);
		head.appendChild(title);
		if (canCopy) {
			const button = page.createElement("button");
			button.type = "button";
			button.className = "udl-copy-button";
			button.setAttribute("aria-label", "Copy code block");
			button.setAttribute("data-copy-code", "");
			button.textContent = "Copy";
			head.appendChild(button);
		}
		wrapper.appendChild(head);
		pre.replaceWith(wrapper);
		wrapper.appendChild(pre);
		pre.className = "udl-code-pre overflow-x-auto";
		pre.tabIndex = 0;
		code.setAttribute("class", language === "" ? "" : `language-${language}`);
		if (diff) {
			colourDiff(code);
		}
	}
	return page.body.innerHTML;
}

function selectionInside(element: Element): boolean {
	const selection = typeof window === "undefined" ? null : window.getSelection?.();
	if (selection === null || selection === undefined || selection.isCollapsed) {
		return false;
	}
	if (selection.toString() === "") {
		return false;
	}
	return element.contains(selection.anchorNode) || element.contains(selection.focusNode);
}

/**
 * Markdown, drawn (29.2): an agent's spec, note or question is text it wrote, so it is
 * sanitised before it is drawn — no script, no handler, no inline style — and its links open in
 * a new tab. Code blocks get a head and a copy button, inline code copies on click, and the
 * rest is styled in one place (45.20, 45.21).
 */
export function Markdown({
	text,
	prefix,
	compact = false,
	inline = false,
	lines,
	linkReferences,
}: MarkdownProps) {
	const html = useMemo(
		() => markdownOf(lines === undefined ? text : previewOf(text), prefix, inline),
		[text, prefix, inline, lines],
	);
	const clipboard = typeof navigator === "undefined" ? undefined : navigator.clipboard;
	const canCopy = typeof clipboard?.writeText === "function";
	const shown = useMemo(() => enhanced(html, canCopy), [html, canCopy]);
	const container = useRef<HTMLDivElement | null>(null);
	const content = useRef<HTMLDivElement | null>(null);
	const timers = useRef(new Map<HTMLElement, number>());
	const announceTimer = useRef<number | null>(null);
	const [announcement, setAnnouncement] = useState("");
	useEffect(
		() => () => {
			for (const timer of timers.current.values()) {
				window.clearTimeout(timer);
			}
			timers.current.clear();
			if (announceTimer.current !== null) {
				window.clearTimeout(announceTimer.current);
			}
		},
		[],
	);
	useEffect(() => {
		const element = container.current;
		if (element === null) {
			return;
		}
		const announce = (): void => {
			setAnnouncement("Copied");
			if (announceTimer.current !== null) {
				window.clearTimeout(announceTimer.current);
			}
			announceTimer.current = window.setTimeout(() => {
				setAnnouncement("");
				announceTimer.current = null;
			}, 1500);
		};
		const later = (target: HTMLElement, reset: () => void): void => {
			const previous = timers.current.get(target);
			if (previous !== undefined) {
				window.clearTimeout(previous);
			}
			timers.current.set(
				target,
				window.setTimeout(() => {
					reset();
					timers.current.delete(target);
				}, 1500),
			);
		};
		const copyInline = async (code: HTMLElement): Promise<void> => {
			const writing = typeof navigator === "undefined" ? undefined : navigator.clipboard;
			if (writing === undefined) {
				return;
			}
			try {
				await writing.writeText(code.textContent ?? "");
			} catch {
				return;
			}
			code.classList.add("udl-inline-copied");
			later(code, () => {
				code.classList.remove("udl-inline-copied");
			});
			announce();
		};
		const handleClick = (event: Event): void => {
			if (!(event.target instanceof Element)) {
				return;
			}
			const button = event.target.closest("button[data-copy-code]");
			if (button instanceof HTMLButtonElement) {
				const wrapper = button.closest(".udl-code");
				const block = wrapper?.querySelector("pre code") ?? wrapper?.querySelector("pre");
				if (block === null || block === undefined) {
					return;
				}
				const writing = typeof navigator === "undefined" ? undefined : navigator.clipboard;
				if (writing === undefined) {
					return;
				}
				const command = wrapper?.classList.contains("udl-code-command") === true;
				const consoleBlock = wrapper?.classList.contains("udl-code-console") === true;
				const textToCopy = copyTextOf(block.textContent ?? "", command, consoleBlock);
				void (async () => {
					try {
						await writing.writeText(textToCopy);
					} catch {
						return;
					}
					button.textContent = "Copied";
					button.setAttribute("aria-label", "Copied");
					later(button, () => {
						button.textContent = "Copy";
						button.setAttribute("aria-label", "Copy code block");
					});
					announce();
				})();
				return;
			}
			const inline = event.target.closest("code.udl-inline-copy");
			if (
				inline instanceof HTMLElement &&
				inline.closest("a") === null &&
				!selectionInside(inline)
			) {
				void copyInline(inline);
			}
		};
		const handleKey = (event: KeyboardEvent): void => {
			if (event.key !== "Enter" && event.key !== " ") {
				return;
			}
			if (!(event.target instanceof Element)) {
				return;
			}
			const code = event.target.closest('code.udl-inline-copy[role="button"]');
			if (!(code instanceof HTMLElement)) {
				return;
			}
			event.preventDefault();
			void copyInline(code);
		};
		element.addEventListener("click", handleClick);
		element.addEventListener("keydown", handleKey);
		return () => {
			element.removeEventListener("click", handleClick);
			element.removeEventListener("keydown", handleKey);
		};
	}, []);
	useEffect(() => {
		const root = content.current;
		if (root === null || shown === "" || linkReferences === undefined) {
			return;
		}
		return linkReferences(root);
	}, [shown, linkReferences]);
	return (
		<div
			className={`udl-md${compact ? " udl-md-compact" : ""}${inline ? " udl-md-inline" : ""}${lines === undefined ? "" : ` udl-md-lines udl-md-lines-${String(Math.max(1, Math.min(3, lines)))}`}`}
			ref={container}
		>
			<div
				className="contents"
				ref={content}
				// biome-ignore lint/security/noDangerouslySetInnerHtml: (sanitised by DOMPurify, above.)
				dangerouslySetInnerHTML={{ __html: shown }}
			/>
			<output aria-live="polite" className="sr-only">
				{announcement}
			</output>
		</div>
	);
}
