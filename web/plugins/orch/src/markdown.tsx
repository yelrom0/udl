import {
	Markdown as BaseMarkdown,
	type MarkdownProps as BaseMarkdownProps,
	headingsOf,
	markdownOf,
	specHeadings,
} from "@udl/ui/markdown";
import type { UIContext } from "@udl/ui-sdk";
import { useCallback, useEffect, useState } from "react";
import {
	candidateRefs,
	linkReferences,
	onReferencesChanged,
	type Reference,
	requestReferences,
} from "./references";

export { headingsOf, markdownOf, specHeadings };
export type { MarkdownEntry as Entry } from "@udl/ui/markdown";

/** What `<Markdown>` is given in the orchestrator: the text and where it is drawn. */
export interface MarkdownProps extends BaseMarkdownProps {
	/** Where the text is drawn: what a reference in it is looked up in (45.22). */
	readonly ctx?: UIContext | undefined;
	readonly project?: string | undefined;
	readonly repo?: string | undefined;
}

export function Markdown({ ctx, project, repo, ...rest }: MarkdownProps) {
	const [version, setVersion] = useState(0);
	useEffect(() => {
		if (ctx === undefined || project === undefined || project === "") {
			return;
		}
		return onReferencesChanged(ctx, project, () => {
			setVersion((one) => one + 1);
		});
	}, [ctx, project]);
	const link = useCallback(
		(root: HTMLElement) => {
			void version;
			if (ctx === undefined || project === undefined || project === "") {
				return;
			}
			const refs = candidateRefs(root);
			if (refs.length === 0) {
				return;
			}
			let alive = true;
			const found = (answer: ReadonlyMap<string, Reference>): void => {
				if (alive && answer.size > 0) {
					linkReferences(root, answer, project);
				}
			};
			void requestReferences(ctx, project, repo ?? "", refs, found).then(found);
			return () => {
				alive = false;
			};
		},
		[ctx, project, repo, version],
	);
	return <BaseMarkdown {...rest} linkReferences={ctx === undefined ? undefined : link} />;
}
