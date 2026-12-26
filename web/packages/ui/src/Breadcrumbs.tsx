/**
 * A page's breadcrumb (45.14): where the reader is, from the top down, and optionally the way
 * back to the page before when it is not on the trail. On a phone it stays on one line: the
 * middle crumbs shorten to `…` (each still opens on a tap), and long titles are cut with the
 * full text in `title`. Never wider than the page.
 */

import { createElement, useEffect, useState } from "react";

/** One crumb: its words and where it opens (none: the page itself). */
export interface Crumb {
	readonly label: string;
	readonly href?: string | undefined;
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
	return createElement(
		"nav",
		{
			"aria-label": "Breadcrumb",
			className: "breadcrumbs text-sm",
			style: { minWidth: 0, maxWidth: "100%", overflow: "hidden" },
		},
		createElement(
			"ul",
			{
				className: "flex-nowrap",
				style: {
					display: "flex",
					flexWrap: "nowrap",
					alignItems: "center",
					minWidth: 0,
					maxWidth: "100%",
				},
			},
			back !== undefined &&
				createElement(
					"li",
					{ style: { minWidth: 0, flex: "0 1 auto", maxWidth: "100%" } },
					createElement(
						"a",
						{
							className: "link link-hover",
							href: back.href,
							title: back.label,
							style: cut(narrow ? "100%" : "12rem"),
						},
						`← ${back.label}`,
					),
				),
			crumbs.map((crumb, index) => {
				const last = index === crumbs.length - 1;
				const middle = !last && index > 0;
				const text = crumb.label;
				return createElement(
					"li",
					{
						key: `${crumb.label} ${String(index)}`,
						style: { minWidth: 0, flex: "0 1 auto", maxWidth: "100%" },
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
									className: "link link-hover",
									href: crumb.href,
									title: text,
									"aria-label": text,
									style: cut(narrow ? "100%" : "16rem"),
								},
								middle && narrow ? "…" : text,
							),
				);
			}),
		),
	);
}
