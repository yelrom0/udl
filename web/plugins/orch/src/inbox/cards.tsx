import type { ReactNode } from "react";
import { LinkChip } from "../linkChip";
import { Section } from "../sections";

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

/** A pull, as the merge lists draw it: its chip, which is a real link to it (Q-8). */
export function PullLink({ url, title }: { readonly url: string; readonly title: string }) {
	return <LinkChip kind="pull" url={url} title={title} />;
}
