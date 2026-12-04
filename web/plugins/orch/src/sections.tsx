import type { DragEvent, ReactNode } from "react";
import { useSyncExternalStore } from "react";
import { type Entry, slugOf } from "./contents";
import { foldedOf, subscribeFold, toggleFold, unfold } from "./folds";

export type { Entry };

/**
 * One line of a page's contents: a link to a section's anchor, its children under it. A child
 * (a spec's own heading) unfolds the section it sits in, not itself: it is that section's body
 * the heading is drawn in.
 */
function ContentsLine({
	entry,
	page,
	section,
}: {
	readonly entry: Entry;
	readonly page: string;
	/** The section this line is drawn in: the entry itself, or the entry it is nested under. */
	readonly section: string;
}) {
	return (
		<li>
			<a
				className="link link-hover"
				href={`#${entry.id}`}
				onClick={() => {
					// (A contents link to a folded section unfolds it: following it is asking to see it.)
					unfold(page, section);
				}}
			>
				{entry.label}
			</a>
			{entry.children !== undefined && entry.children.length > 0 && (
				<ol className="ml-4">
					{entry.children.map((child) => (
						<ContentsLine entry={child} key={child.id} page={page} section={section} />
					))}
				</ol>
			)}
		</li>
	);
}

/**
 * A page's contents (29.14): a link to each of its sections by anchor, under the breadcrumb, so
 * a long page can be jumped through — a spec's own headings nested under the spec's entry.
 */
export function Contents({
	entries,
	page,
}: {
	readonly entries: readonly Entry[];
	readonly page: string;
}) {
	if (entries.length === 0) {
		return null;
	}
	return (
		<nav
			aria-label="Contents"
			className="rounded-lg border border-base-content/20 p-3 text-sm shadow-sm"
		>
			<h2 className="text-xs font-semibold uppercase opacity-70">Contents</h2>
			<ol className="flex flex-col gap-1">
				{entries.map((entry) => (
					<ContentsLine entry={entry} key={entry.id} page={page} section={entry.id} />
				))}
			</ol>
		</nav>
	);
}

/** Whether `id` of `page` is folded, as the reader left it, told when it changes. */
function useFolded(page: string, id: string): boolean {
	// (The store is outside React, so React is told when it changes rather than polling it.)
	return useSyncExternalStore(
		(told) => subscribeFold(told),
		() => foldedOf(page).has(id),
		() => false,
	);
}

/**
 * A section of a page (29.14): its heading is a button that folds and unfolds it — open by
 * default, `aria-expanded` saying which — and what it holds is drawn only while it is open. The
 * header keeps room for an action (a spec's Edit), outside the button so neither is nested.
 */
export function Section({
	actions,
	badge,
	children,
	id,
	label,
	onDragOver,
	onDrop,
	page,
	title,
}: {
	readonly actions?: ReactNode;
	/** What the section holds, as a count: drawn even when the section is folded (a card's own). */
	readonly badge?: ReactNode;
	readonly children: ReactNode;
	readonly id: string;
	/** What it is called to a screen reader, when that differs from its heading (an agent's own). */
	readonly label?: string | undefined;
	/** A pane that something is dropped on keeps its handlers (the board's). */
	readonly onDragOver?: ((event: DragEvent<HTMLElement>) => void) | undefined;
	readonly onDrop?: ((event: DragEvent<HTMLElement>) => void) | undefined;
	readonly page: string;
	readonly title: string;
}) {
	const folded = useFolded(page, id);
	return (
		<section
			aria-label={label ?? title}
			className="flex flex-col gap-2 rounded-lg border border-base-content/20 p-3 shadow-sm"
			id={id}
			onDragOver={onDragOver}
			onDrop={onDrop}
		>
			<header className="flex items-baseline justify-between gap-2">
				<button
					aria-expanded={!folded}
					className="flex items-baseline gap-2 text-left text-sm font-semibold"
					onClick={() => {
						toggleFold(page, id);
					}}
					type="button"
				>
					<span aria-hidden="true" className="text-xs opacity-70">
						{folded ? "▸" : "▾"}
					</span>
					{title}
				</button>
				{badge}
				{!folded && actions}
			</header>
			{!folded && children}
		</section>
	);
}

/** The entry a section adds to a page's contents: its id, its title. */
export function entryOf(id: string, title: string): Entry {
	return { id, label: title };
}

/** A spec's entry: its own anchor, and the headings the drawn spec anchors under it. */
export function specEntry(headings: readonly Entry[]): Entry {
	return { id: "spec", label: "Spec", children: headings };
}

/** A section's anchor from its title, when a page does not give one. */
export function anchorOf(title: string): string {
	return slugOf(title);
}
