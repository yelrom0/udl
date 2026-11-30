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
