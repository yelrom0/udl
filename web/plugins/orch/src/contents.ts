/**
 * A page's contents (29.14): the sections it is made of, as links to their anchors, and the
 * headings inside a markdown spec, nested under the spec's own entry.
 */

/** One line of a page's contents: where it goes, what it says, and what sits under it. */
export interface Entry {
	readonly id: string;
	readonly label: string;
	readonly children?: readonly Entry[] | undefined;
}

/** `text` as an anchor: lower case, its words joined by `-`, nothing that is not a word. */
export function slugOf(text: string): string {
	return text
		.toLowerCase()
		.replace(/[^\p{L}\p{N}]+/gu, "-")
		.replace(/^-+|-+$/g, "");
}

/** A heading of a spec, as markdown writes it: `###` or deeper, its text. */
const HEADING = /^#{3,6}[ \t]+(.+?)[ \t]*#*[ \t]*$/;

/**
 * A spec's headings, as the contents list them: `###` and deeper (a spec's `##` is its subject,
 * not a section), each with the anchor the drawn spec gives it, and a number when two share a
 * text so no two anchors collide.
 */
export function specEntries(text: string): readonly Entry[] {
	const seen = new Map<string, number>();
	const entries: Entry[] = [];
	for (const line of text.split("\n")) {
		const heading = HEADING.exec(line);
		if (heading === null) {
			continue;
		}
		const label = heading[1] ?? "";
		const slug = slugOf(label);
		if (slug === "") {
			continue;
		}
		const count = (seen.get(slug) ?? 0) + 1;
		seen.set(slug, count);
		entries.push({ id: `spec-${count === 1 ? slug : `${slug}-${String(count)}`}`, label });
	}
	return entries;
}
