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
import { createElement } from "react";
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
	if (crumbs.length === 0 && back === undefined) {
		return null;
	}
	return createElement(
		"nav",
		{ "aria-label": "Breadcrumb", className: "breadcrumbs min-w-0 max-w-full overflow-hidden text-sm" },
		createElement(
			"ul",
			{ className: "flex-nowrap" },
			back !== undefined &&
				createElement(
					"li",
					{ className: "min-w-0 flex-none" },
					createElement(
						"a",
						{
							className: "link link-hover inline-block max-w-[12rem] truncate align-bottom",
							href: back.href,
							title: back.label,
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
					{ key: `${crumb.label} ${String(index)}`, className: "min-w-0" },
					crumb.href === undefined
						? createElement(
								"span",
								{
									"aria-current": "page",
									className: "inline-block max-w-[12rem] truncate align-bottom sm:max-w-[20rem]",
									title: text,
								},
								text,
							)
						: createElement(
								"a",
								{
									className: `link link-hover inline-block max-w-[10rem] truncate align-bottom sm:max-w-[16rem]${middle ? " before:content-['…'] sm:before:content-none" : ""}`,
									href: crumb.href,
									title: text,
									"aria-label": text,
								},
								middle ? createElement("span", { className: "hidden sm:inline" }, text) : text,
							),
				);
			}),
		),
	);
}
