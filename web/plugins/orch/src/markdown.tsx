import DOMPurify from "dompurify";
import { marked } from "marked";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Entry } from "./contents";
import { slugOf } from "./contents";

/** What `<Markdown>` is given: the text, as a spec, a note or a question's thread writes it. */
export interface MarkdownProps {
	readonly text: string;
	/** What its headings' anchors start with, when the page lists them (29.14); none by default. */
	readonly prefix?: string | undefined;
}

/**
 * A link, made safe to open: `target="_blank"` with `rel="noopener noreferrer"`, so a page an
 * agent linked to cannot reach back through `window.opener` — and so the reader keeps udl's
 * page open behind it.
 */
function opened(html: string): string {
	const page = new DOMParser().parseFromString(html, "text/html");
	for (const link of page.querySelectorAll("a[href]")) {
		link.setAttribute("target", "_blank");
		link.setAttribute("rel", "noopener noreferrer");
	}
	return page.body.innerHTML;
}

/**
 * `text` as HTML: parsed as markdown, sanitised, its links opened in a new tab. With a `prefix`
 * its `###` and deeper headings are anchored (`<prefix>-<slug>`), so a page's contents can link
 * to them (29.14); without one — a note, a thread — it carries no anchors to collide with.
 */
export function markdownOf(text: string, prefix?: string): string {
	// (No inline styles: the shell's CSP forbids them, and a spec has no reason to carry one.)
	const html = opened(
		DOMPurify.sanitize(marked.parse(text, { async: false }), { FORBID_ATTR: ["style"] }),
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
export function headingsOf(html: string): readonly Entry[] {
	const page = new DOMParser().parseFromString(html, "text/html");
	const entries: Entry[] = [];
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
export function specHeadings(text: string): readonly Entry[] {
	return headingsOf(markdownOf(text, "spec"));
}

/** One top-level part of a markdown answer: HTML to draw, or a code block with a copy button. */
type Piece =
	| { readonly id: string; readonly kind: "html"; readonly html: string }
	| { readonly id: string; readonly kind: "code"; readonly text: string };

/** Split sanitised HTML into its top-level parts, keeping each code block's text whole (45.20). */
function piecesOf(html: string): readonly Piece[] {
	const page = new DOMParser().parseFromString(html, "text/html");
	const pieces: Piece[] = [];
	for (const node of [...page.body.childNodes]) {
		const id = `piece-${pieces.length}`;
		if (node instanceof Element && node.tagName === "PRE") {
			const code = node.querySelector("code");
			pieces.push({ id, kind: "code", text: code?.textContent ?? node.textContent ?? "" });
			continue;
		}
		const holder = page.createElement("div");
		holder.appendChild(node.cloneNode(true));
		pieces.push({ id, kind: "html", html: holder.innerHTML });
	}
	return pieces;
}

/** A code block, with a copy button when the browser gives one (45.20). */
function CodeBlock({ text }: { readonly text: string }) {
	const [copied, setCopied] = useState(false);
	const timer = useRef<number | null>(null);
	useEffect(
		() => () => {
			if (timer.current !== null) {
				window.clearTimeout(timer.current);
			}
		},
		[],
	);
	const clipboard = typeof navigator === "undefined" ? undefined : navigator.clipboard;
	const canCopy = typeof clipboard?.writeText === "function";
	const copy = async (): Promise<void> => {
		if (clipboard === undefined) {
			return;
		}
		try {
			await clipboard.writeText(text);
		} catch {
			return;
		}
		setCopied(true);
		if (timer.current !== null) {
			window.clearTimeout(timer.current);
		}
		timer.current = window.setTimeout(() => {
			setCopied(false);
			timer.current = null;
		}, 1500);
	};
	return (
		<div className="relative min-w-0 max-w-full">
			<pre className="overflow-x-auto rounded-lg bg-base-200 p-3 text-xs">
				<code className="font-mono">{text}</code>
			</pre>
			{canCopy && (
				<button
					aria-label={copied ? "Copied" : "Copy code block"}
					className="btn btn-xs btn-ghost absolute right-2 top-2"
					onClick={() => {
						void copy();
					}}
					type="button"
				>
					{copied ? "Copied" : "Copy"}
				</button>
			)}
			<output aria-live="polite" className="sr-only">
				{copied ? "Copied" : ""}
			</output>
		</div>
	);
}

/**
 * Markdown, drawn (29.2): an agent's spec, note or question is text it wrote, so it is
 * sanitised before it is drawn — no script, no handler, no inline style — and its links open in
 * a new tab. A code block gets a copy button (45.20).
 */
export function Markdown({ text, prefix }: MarkdownProps) {
	const html = useMemo(() => markdownOf(text, prefix), [text, prefix]);
	const pieces = useMemo(() => piecesOf(html), [html]);
	return (
		<div className="flex min-w-0 flex-col gap-2 text-sm [&_a]:link [&_code]:font-mono [&_h1]:text-xl [&_h1]:font-semibold [&_h2]:text-lg [&_h2]:font-semibold [&_ul]:list-disc [&_ul]:pl-5">
			{pieces.map((piece) =>
				piece.kind === "code" ? (
					<CodeBlock key={piece.id} text={piece.text} />
				) : (
					<div
						className="contents"
						// biome-ignore lint/security/noDangerouslySetInnerHtml: (sanitised by DOMPurify, above.)
						dangerouslySetInnerHTML={{ __html: piece.html }}
						key={piece.id}
					/>
				),
			)}
		</div>
	);
}
