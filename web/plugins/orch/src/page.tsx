import type { Crumb, UIContext } from "@udl/ui-sdk";
import { Breadcrumbs } from "@udl/ui-sdk/react";
import { type ReactNode, useEffect } from "react";
import { SearchBox } from "./searchBox";

export type { Crumb } from "@udl/ui-sdk";

/** The path under `/ui` (and any workspace), for comparing a crumb with the page before. */
function pathOf(href: string): string {
	const withoutQuery = href.split(/[?#]/)[0] ?? href;
	const stripped = withoutQuery.replace(/^\/ui\/w\/[^/]+(?=\/|$)/, "").replace(/^\/ui(?=\/|$)/, "");
	if (stripped === "") {
		return "/";
	}
	return stripped.startsWith("/") ? stripped : `/${stripped}`;
}

/** What a page is given by the shell's own frame: its heading, where it sits, and what it says. */
export interface PageProps {
	readonly title: string;
	/** Where the reader is, from the plugin's home down (29.13): the last is the page itself. */
	readonly crumbs?: readonly Crumb[] | undefined;
	/** The shell's context, for the header's search box (29.15); without it, no box. */
	readonly ctx?: UIContext | undefined;
	/** The query the page is showing, if it is the search page (the box's text). */
	readonly query?: string | undefined;
	readonly children?: ReactNode;
}

/**
 * A page's frame (29.2): its breadcrumb, its heading, and what it draws. Every route the
 * manifest contributes is drawn inside one, so a route that renders is a route that says where
 * the reader is — and every crumb but the last steps back up a page.
 */
export function Page({ title, crumbs, ctx, query, children }: PageProps) {
	useEffect(() => {
		ctx?.remember?.(title);
	}, [ctx, title]);
	const here = pathOf(window.location.pathname);
	const workspace = /^\/ui\/w\/([^/]+)(?:\/|$)/.exec(window.location.pathname)?.[1] ?? "default";
	const previous = ctx?.cameFrom?.() ?? null;
	const sameWorkspace = previous === null || previous.workspace === workspace;
	const onTrail =
		previous === null ||
		(sameWorkspace &&
			(previous.path === here ||
				(crumbs ?? []).some(
					(crumb) => crumb.href !== undefined && pathOf(crumb.href) === previous.path,
				)));
	const back =
		previous !== null && !onTrail
			? {
					label:
						previous.title === ""
							? "Back"
							: sameWorkspace
								? previous.title
								: `${previous.title} (${previous.workspace})`,
					href: sameWorkspace
						? (ctx?.lastAddress?.(previous.path) ?? previous.address)
						: previous.address,
				}
			: undefined;
	const shownCrumbs = (crumbs ?? []).map((crumb) =>
		crumb.href === undefined
			? crumb
			: { label: crumb.label, href: ctx?.lastAddress?.(pathOf(crumb.href)) ?? crumb.href },
	);
	return (
		<section className="flex flex-col gap-4">
			<Breadcrumbs back={back} crumbs={shownCrumbs} />
			<header className="flex flex-wrap items-baseline justify-between gap-2">
				<h1 className="text-2xl font-semibold">{title}</h1>
				{ctx !== undefined && <SearchBox value={query} navigate={ctx.navigate} />}
			</header>
			{children}
		</section>
	);
}

/** What a page says before it has anything else: the one line of what it is for. */
export function Said({ children }: { readonly children: ReactNode }) {
	return <p className="text-sm opacity-70">{children}</p>;
}
