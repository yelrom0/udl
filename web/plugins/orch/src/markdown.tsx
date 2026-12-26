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

/**
 * Add the scroll wrapper and, when the browser can copy, a copy button around every code block
 * (45.20) — at any depth, so a block inside a numbered step or a quote has one too. The button
 * is our own markup, added after DOMPurify has run, never taken from the text.
 */
function withCodeButtons(html: string, canCopy: boolean): string {
	const page = new DOMParser().parseFromString(html, "text/html");
	for (const claimed of page.querySelectorAll("[data-copy-code]")) {
		claimed.removeAttribute("data-copy-code");
	}
	for (const pre of page.querySelectorAll("pre")) {
		const wrapper = page.createElement("div");
		wrapper.className = "code-block relative min-w-0 max-w-full";
		pre.className = "overflow-x-auto rounded-lg bg-base-200 p-3 text-xs";
		pre.replaceWith(wrapper);
		wrapper.appendChild(pre);
		if (!canCopy) {
			continue;
		}
		const button = page.createElement("button");
		button.type = "button";
		button.className = "btn btn-xs btn-ghost absolute right-2 top-2";
		button.setAttribute("aria-label", "Copy code block");
		button.setAttribute("data-copy-code", "");
		button.textContent = "Copy";
		wrapper.appendChild(button);
	}
	return page.body.innerHTML;
}

/**
 * Markdown, drawn (29.2): an agent's spec, note or question is text it wrote, so it is
 * sanitised before it is drawn — no script, no handler, no inline style — and its links open in
 * a new tab. Every code block gets a copy button (45.20), at any depth.
 */
export function Markdown({ text, prefix }: MarkdownProps) {
	const html = useMemo(() => markdownOf(text, prefix), [text, prefix]);
	const clipboard = typeof navigator === "undefined" ? undefined : navigator.clipboard;
	const canCopy = typeof clipboard?.writeText === "function";
	const shown = useMemo(() => withCodeButtons(html, canCopy), [html, canCopy]);
	const container = useRef<HTMLDivElement | null>(null);
	const timers = useRef(new Map<HTMLButtonElement, number>());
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
		const handle = (event: Event): void => {
			if (!(event.target instanceof Element)) {
				return;
			}
			const button = event.target.closest("button[data-copy-code]");
			if (!(button instanceof HTMLButtonElement)) {
				return;
			}
			const block = button.parentElement?.querySelector("pre");
			if (block === null || block === undefined) {
				return;
			}
			const writing = typeof navigator === "undefined" ? undefined : navigator.clipboard;
			if (writing === undefined) {
				return;
			}
			void (async () => {
				try {
					await writing.writeText(block.textContent ?? "");
				} catch {
					return;
				}
				button.textContent = "Copied";
				button.setAttribute("aria-label", "Copied");
				const previous = timers.current.get(button);
				if (previous !== undefined) {
					window.clearTimeout(previous);
				}
				timers.current.set(
					button,
					window.setTimeout(() => {
						button.textContent = "Copy";
						button.setAttribute("aria-label", "Copy code block");
						timers.current.delete(button);
					}, 1500),
				);
				setAnnouncement("Copied");
				if (announceTimer.current !== null) {
					window.clearTimeout(announceTimer.current);
				}
				announceTimer.current = window.setTimeout(() => {
					setAnnouncement("");
					announceTimer.current = null;
				}, 1500);
			})();
		};
		element.addEventListener("click", handle);
		return () => {
			element.removeEventListener("click", handle);
		};
	}, []);
	return (
		<div
			className="flex min-w-0 flex-col gap-2 text-sm [&_a]:link [&_code]:font-mono [&_h1]:text-xl [&_h1]:font-semibold [&_h2]:text-lg [&_h2]:font-semibold [&_ul]:list-disc [&_ul]:pl-5"
			ref={container}
		>
			<div
				className="contents"
				// biome-ignore lint/security/noDangerouslySetInnerHtml: (sanitised by DOMPurify, above.)
				dangerouslySetInnerHTML={{ __html: shown }}
			/>
			<output aria-live="polite" className="sr-only">
				{announcement}
			</output>
		</div>
	);
}
