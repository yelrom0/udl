/**
 * --------
 * - react -
 * --------
 *
 * `react(Component)`: the mount contract over React, for a plugin built with React (the shell's
 * own framework, but a plugin may use any). React is this entry's peer dependency only, so a
 * plugin that doesn't use it never pulls it in.
 */

import type { ReactNode } from "react";
import { createElement, useEffect, useState } from "react";
import { flushSync } from "react-dom";
import { createRoot } from "react-dom/client";
import type { Crumb, Mount, UIContext } from "./index";

export type { FieldWidgetProps, FormValue, SchemaFormProps } from "./SchemaForm";
export { SchemaForm } from "./SchemaForm";

/** A component a plugin mounts: its props, and the shell's context (as `ctx`). */
export type Component<P> = (props: P & { ctx: UIContext }) => ReactNode;

/**
 * `Component`, as a `Mount`: it is drawn into the target with its props and the context, drawn
 * again when `update` brings other props, and unmounted when `unmount` is called.
 */
export function react<P extends object>(Component: Component<P>): Mount<P> {
	return (target, props, ctx) => {
		const root = createRoot(target);
		const draw = (next: P): void => {
			// (Flushed, so the target is drawn when mount and update return: the contract is the
			// same for a plain-DOM mount and a React one, and the shell's tests need no waiting.)
			flushSync(() => {
				root.render(createElement(Component, { ...next, ctx }));
			});
		};
		draw(props);
		return {
			update: draw,
			unmount: () => {
				root.unmount();
			},
		};
	};
}

/** Whether the page is at a phone's width (below Tailwind's `sm` breakpoint). */
function useNarrow(): boolean {
	const [narrow, setNarrow] = useState(() =>
		typeof window !== "undefined" && typeof window.matchMedia === "function"
			? window.matchMedia("(max-width: 639px)").matches
			: false,
	);
	useEffect(() => {
		if (typeof window === "undefined" || typeof window.matchMedia !== "function") {
			return;
		}
		const query = window.matchMedia("(max-width: 639px)");
		const onChange = (): void => {
			setNarrow(query.matches);
		};
		onChange();
		query.addEventListener("change", onChange);
		return () => {
			query.removeEventListener("change", onChange);
		};
	}, []);
	return narrow;
}

/**
 * A page's breadcrumb (45.14): where the reader is, from the top down, and optionally the way
 * back to the page before when it is not on the trail. On a phone it stays on one line: the
 * middle crumbs shorten to `…` (each still opens on a tap), and long titles are cut with the
 * full text in `title`. Never wider than the page.
 */
export function Breadcrumbs({
	crumbs,
	back,
}: {
	readonly crumbs: readonly Crumb[];
	readonly back?: { readonly label: string; readonly href: string } | undefined;
}) {
	const narrow = useNarrow();
	if (crumbs.length === 0 && back === undefined) {
		return null;
	}
	const cut = (width: string): Record<string, string> => ({
		display: "inline-block",
		maxWidth: width,
		overflow: "hidden",
		textOverflow: "ellipsis",
		whiteSpace: "nowrap",
	});
	const linkStyle = (width: string): Record<string, string> => ({
		...cut(width),
		color: "inherit",
		textDecorationLine: "underline",
		textUnderlineOffset: "2px",
	});
	const itemStyle: Record<string, string> = {
		display: "flex",
		alignItems: "center",
		minWidth: "0",
		flex: "0 1 auto",
		maxWidth: "100%",
	};
	const items: ReactNode[] = [];
	if (back !== undefined) {
		items.push(
			createElement(
				"li",
				{ key: "back", style: itemStyle },
				createElement(
					"a",
					{
						href: back.href,
						title: back.label,
						style: linkStyle(narrow ? "100%" : "12rem"),
					},
					`← ${back.label}`,
				),
			),
		);
	}
	for (const [index, crumb] of crumbs.entries()) {
		const last = index === crumbs.length - 1;
		const middle = !last && index > 0;
		const text = crumb.label;
		items.push(
			createElement(
				"li",
				{
					key: `${crumb.label} ${String(index)}`,
					style: itemStyle,
				},
				crumb.href === undefined
					? createElement(
							"span",
							{
								"aria-current": "page",
								title: text,
								style: cut(narrow ? "100%" : "20rem"),
							},
							text,
						)
					: createElement(
							"a",
							{
								href: crumb.href,
								title: text,
								"aria-label": text,
								style: linkStyle(narrow ? "100%" : "16rem"),
							},
							middle && narrow ? "…" : text,
						),
			),
		);
	}
	const spaced: ReactNode[] = [];
	for (const [index, item] of items.entries()) {
		if (index > 0) {
			spaced.push(
				createElement(
					"span",
					{
						key: `separator ${String(index)}`,
						"aria-hidden": "true",
						style: {
							flex: "none",
							marginLeft: "0.35rem",
							marginRight: "0.35rem",
							opacity: 0.6,
						},
					},
					"›",
				),
			);
		}
		spaced.push(item);
	}
	return createElement(
		"nav",
		{
			"aria-label": "Breadcrumb",
			style: {
				minWidth: 0,
				maxWidth: "100%",
				overflow: "hidden",
				fontSize: "0.875rem",
				lineHeight: "1.25rem",
				paddingBlock: "0.5rem",
			},
		},
		createElement(
			"ul",
			{
				style: {
					display: "flex",
					flexWrap: "nowrap",
					alignItems: "center",
					minWidth: 0,
					maxWidth: "100%",
					listStyle: "none",
					margin: 0,
					padding: 0,
				},
			},
			spaced,
		),
	);
}
