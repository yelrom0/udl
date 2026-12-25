/**
 * The Settings list (45.7): the second navigation beside a settings page, grouped into You,
 * People, Connections and udl, with empty groups left out. It shows only the settings pages this
 * person may open, so the list is the same set the main menu's Settings entry leads into.
 *
 * At a wide width it stands beside the page. On a phone it is a closed `<details>` whose summary
 * says where one is, so the page itself starts in the first screen; it opens with a tap or Enter
 * and starts closed again on the next page.
 */

import { Link, useLocation } from "@tanstack/react-router";
import {
	type SettingsGroup,
	settingsCurrentTitle,
	settingsGroups,
	settingsTitle,
} from "../people/nav";
import type { NavEntry } from "../plugins/registry";

function SettingsGroups({ groups }: { groups: readonly SettingsGroup[] }) {
	return (
		<>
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
		</>
	);
}

export function SettingsNav({ pages }: { pages: readonly NavEntry[] }) {
	const at = useLocation({ select: (location) => location.pathname });
	const path = at.replace(/^\/ui(?=\/)/, "") || "/";
	const groups = settingsGroups(pages);
	return (
		<>
			<nav
				aria-label="Settings"
				className="udl-settings-nav hidden w-56 shrink-0 border-r border-base-300 bg-base-100 p-4 lg:block"
			>
				<SettingsGroups groups={groups} />
			</nav>
			<nav
				aria-label="Settings"
				className="w-full shrink-0 border-b border-base-300 bg-base-100 lg:hidden"
			>
				<details key={path}>
					<summary className="cursor-pointer px-4 py-2 font-medium">
						{settingsCurrentTitle(path, pages)}
					</summary>
					<div className="p-4">
						<SettingsGroups groups={groups} />
					</div>
				</details>
			</nav>
		</>
	);
}
