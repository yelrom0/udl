/** The markdown reader loaded only when a page first draws formatted text. */

import { lazy, Suspense } from "react";
import type { MarkdownProps } from "./markdown";

const Reader = lazy(() => import("./markdown").then((found) => ({ default: found.Markdown })));

/** `<Markdown>` as the shell draws it: the reader arrives in its own chunk on first use. */
export function LazyMarkdown(props: MarkdownProps) {
	return (
		<Suspense fallback={<span>{props.text}</span>}>
			<Reader {...props} />
		</Suspense>
	);
}

export type { MarkdownProps };
