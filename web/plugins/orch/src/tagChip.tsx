import { searchHref, tagQuery } from "./search";

/** What `<TagChip>` is given: one of a task's tags. */
export interface TagChipProps {
	/** The tag, as a lowercase slug. */
	readonly tag: string;
}

/**
 * One of a task's tags (29.15), as a chip that is a link to the search for it: clicking `bug`
 * shows what carries it. It is a plain anchor — the same page, so the browser's own Back works
 * and the URL can be shared.
 */
export function TagChip({ tag }: TagChipProps) {
	return (
		<a
			className="badge badge-outline badge-sm border-base-content/20"
			href={searchHref(tagQuery(tag))}
			title={`Every task tagged ${tag}`}
		>
			{tag}
		</a>
	);
}

/** A task's tags, as its chips, or nothing when it has none. */
export function TagChips({ tags }: { readonly tags: readonly string[] }) {
	if (tags.length === 0) {
		return null;
	}
	return (
		<ul className="flex flex-wrap items-center gap-1" aria-label="Tags">
			{tags.map((tag) => (
				<li key={tag}>
					<TagChip tag={tag} />
				</li>
			))}
		</ul>
	);
}
