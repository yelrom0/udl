/**
 * The Settings list (45.7): the second navigation beside a settings page, grouped into You,
 * People, Connections and udl, with empty groups left out. It shows only the settings pages this
 * person may open, so the list is the same set the main menu's Settings entry leads into.
 */

import { Link } from "@tanstack/react-router";
import { settingsGroups, settingsTitle } from "../people/nav";
import type { NavEntry } from "../plugins/registry";

export function SettingsNav({ pages }: { pages: readonly NavEntry[] }) {
	const groups = settingsGroups(pages);
	return (
		<nav
			aria-label="Settings"
			className="w-full shrink-0 border-b border-base-300 bg-base-100 p-4 lg:w-56 lg:border-r lg:border-b-0"
		>
			{groups.map((group) => (
				<div key={group.title} className="mb-4 last:mb-0">
					<h2 className="mb-1 px-2 text-xs font-semibold uppercase tracking-wide opacity-60">
						{group.title}
					</h2>
					<ul className="menu menu-sm w-full p-0">
						{group.pages.map((page) => (
							<li key={`${page.plugin.name}:${page.to}`}>
								<Link to={page.to} activeProps={{ className: "menu-active" }}>
									{settingsTitle(page)}
								</Link>
							</li>
						))}
					</ul>
				</div>
			))}
		</nav>
	);
}
