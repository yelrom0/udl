import type { ReactNode } from "react";
import { LinkChip } from "../linkChip";
import { Section } from "../sections";

/** A card with a clear edge (DESIGN.md's rule: a base-content 20 % border and a shadow). */
const CARD = "card border border-base-content/20 bg-base-100 shadow-sm";

/**
 * One of the inbox's cards: its title, how many things are in it, and what is in it. Named, so
 * a reader (or a test) can tell one card from another.
 */
export function Card({
	title,
	count,
	aside,
	children,
	id,
	page,
}: {
	readonly title: string;
	readonly count?: number | undefined;
	readonly aside?: ReactNode;
	readonly children: ReactNode;
	/** Where the card is, for a page that links to it (29.14's contents list). */
	readonly id?: string | undefined;
	/** The page it is a card of, which remembers what was folded (29.14). */
	readonly page?: string | undefined;
}) {
	return (
		<Section
			actions={aside === undefined ? null : <span className="ml-auto">{aside}</span>}
			// (The count is what the card holds, so it stays when the card is folded.)
			badge={
				count === undefined ? null : <span className="badge badge-ghost badge-sm">{count}</span>
			}
			id={id ?? ""}
			page={page ?? ""}
			title={title}
		>
			{children}
		</Section>
	);
}

/** One of the three numbers at the top: what it counts, the number, and what it is made of. */
function Count({
	label,
	value,
	note,
}: {
	readonly label: string;
	readonly value: number;
	readonly note: string;
}) {
	return (
		<fieldset className={`${CARD} p-4`}>
			<legend className="px-1 text-sm opacity-70">{label}</legend>
			<p className="text-3xl font-semibold">{value}</p>
			<p className="text-xs opacity-70">{note}</p>
		</fieldset>
	);
}

/**
 * The three counts the inbox is (28.4), side by side: what is ready to merge (and what is coming
 * or held behind it), what is being asked (and how much of it blocks), and what only a person
 * can do (and when).
 */
export function Counts({
	ready,
	coming,
	held,
	questions,
	blocking,
	now,
	after,
	later,
}: {
	readonly ready: number;
	readonly coming: number;
	readonly held: number;
	readonly questions: number;
	readonly blocking: number;
	readonly now: number;
	readonly after: number;
	readonly later: number;
}) {
	return (
		<div className="grid gap-4 sm:grid-cols-3">
			<Count label="Ready to merge" value={ready} note={`${coming} coming soon · ${held} held`} />
			<Count
				label="Open questions"
				value={questions}
				note={blocking === 0 ? "none blocking" : `${blocking} blocking`}
			/>
			<Count
				label="To action"
				value={now + after + later}
				note={`${now} now · ${after} after · ${later} later`}
			/>
		</div>
	);
}

/** A pull, as the merge lists draw it: its chip, which is a real link to it (Q-8). */
export function PullLink({ url, title }: { readonly url: string; readonly title: string }) {
	return <LinkChip kind="pull" url={url} title={title} />;
}
