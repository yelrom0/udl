import type { UIContext } from "@udl/ui-sdk";
import type { ReactNode } from "react";
import { SearchBox } from "./searchBox";

/** A crumb: a page on the way here, or (the last) the page itself, which is never a link. */
export interface Crumb {
	readonly label: string;
	/** Where the crumb goes; the page itself has none. */
	readonly href?: string | undefined;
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
	return (
		<section className="flex flex-col gap-4">
			{crumbs !== undefined && crumbs.length > 0 && (
				<nav aria-label="Breadcrumb" className="breadcrumbs text-sm">
					<ul>
						{crumbs.map((crumb, index) => (
							<li key={`${crumb.label} ${String(index)}`}>
								{crumb.href === undefined ? (
									<span aria-current="page">{crumb.label}</span>
								) : (
									<a className="link link-hover" href={crumb.href}>
										{crumb.label}
									</a>
								)}
							</li>
						))}
					</ul>
				</nav>
			)}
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
