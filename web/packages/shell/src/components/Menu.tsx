/**
 * The main menu (45.8): today's pages, cut by the hidden addresses kept in the `nav`
 * preference. Its Edit menu button turns every entry into a star; outside editing the hidden
 * entries sit behind a More button, with their live counts added up there so nothing waiting is
 * lost. The Settings entry is one of the entries and may be hidden too.
 */

import { Link } from "@tanstack/react-router";
import { useEffect, useState } from "react";
import { cleanPath, hiddenOf, type MenuEntry, menuEntries, menuOf } from "../people/nav";
import type { NavEntry } from "../plugins/registry";
import { preferences, usePreferences } from "../stores/preferences";
import { Icon } from "./Icon";

function Count({ count }: { count: number | undefined }) {
	if (count === undefined || count <= 0) {
		return null;
	}
	return (
		<span className="badge badge-sm" data-testid="nav-count">
			{count}
			<span className="sr-only"> waiting</span>
		</span>
	);
}

function MenuLink({
	page,
	settingsActive,
	onNavigate,
}: {
	readonly page: MenuEntry;
	readonly settingsActive: boolean;
	readonly onNavigate: () => void;
}) {
	const active =
		page.settingsEntry === true ? (settingsActive ? "menu-active" : undefined) : undefined;
	return (
		<li key={`${page.plugin.name}:${page.to}`}>
			<Link
				to={page.to}
				className={active}
				activeProps={{ className: "menu-active" }}
				onClick={onNavigate}
			>
				{page.title}
				<Count count={page.count} />
			</Link>
		</li>
	);
}

export function Menu({
	pages,
	path,
	settingsActive,
	onNavigate,
}: {
	readonly pages: readonly NavEntry[];
	readonly path: string;
	readonly settingsActive: boolean;
	readonly onNavigate: () => void;
}) {
	const hidden = hiddenOf(usePreferences((state) => state.values.nav));
	const entries = menuEntries(pages);
	const view = menuOf(entries, hidden, path);
	const hiddenSet = new Set(hidden.map(cleanPath));
	const [editing, setEditing] = useState(false);
	const [morePath, setMorePath] = useState<string | null>(null);

	useEffect(() => {
		if (!editing) {
			return;
		}
		const onKey = (event: KeyboardEvent) => {
			if (event.key === "Escape") {
				event.preventDefault();
				setEditing(false);
			}
		};
		window.addEventListener("keydown", onKey);
		return () => {
			window.removeEventListener("keydown", onKey);
		};
	}, [editing]);

	const save = (next: readonly string[]) => {
		void preferences.getState().set("nav", { hidden: [...next] });
	};

	const toggle = (page: MenuEntry) => {
		const address = cleanPath(page.to);
		const next = hiddenSet.has(address)
			? hidden.filter((one) => cleanPath(one) !== address)
			: [...hidden, address];
		save(next);
	};

	const showAll = () => {
		const known = new Set(entries.map((page) => cleanPath(page.to)));
		save(hidden.filter((one) => !known.has(cleanPath(one))));
	};

	const expanded = view.open || morePath === path;

	return (
		<ul className="menu min-h-full w-56 bg-base-200 p-2">
			{editing ? (
				<>
					{entries.map((page) => {
						const address = cleanPath(page.to);
						const on = !hiddenSet.has(address);
						return (
							<li key={`${page.plugin.name}:${page.to}`} className="flex items-center gap-2">
								<button
									type="button"
									className="btn btn-ghost btn-square btn-sm"
									aria-pressed={on}
									aria-label={`${page.title} star`}
									onClick={() => toggle(page)}
								>
									<span aria-hidden="true">{on ? "★" : "☆"}</span>
								</button>
								<span>{page.title}</span>
							</li>
						);
					})}
					<li>
						<button type="button" className="btn btn-sm" onClick={showAll}>
							Show all
						</button>
					</li>
					<li>
						<button type="button" className="btn btn-sm" onClick={() => setEditing(false)}>
							Done
						</button>
					</li>
				</>
			) : (
				<>
					{view.shown.map((page) => (
						<MenuLink
							key={`${page.plugin.name}:${page.to}`}
							page={page}
							settingsActive={settingsActive}
							onNavigate={onNavigate}
						/>
					))}
					{view.more.length > 0 && (
						<li>
							<button
								type="button"
								aria-expanded={expanded}
								onClick={() => setMorePath(expanded ? null : path)}
							>
								More
								<Count count={view.count} />
							</button>
						</li>
					)}
					{expanded &&
						view.more.map((page) => (
							<MenuLink
								key={`${page.plugin.name}:${page.to}`}
								page={page}
								settingsActive={settingsActive}
								onNavigate={onNavigate}
							/>
						))}
					<li>
						<button
							type="button"
							className="btn btn-ghost btn-sm"
							aria-label="Edit menu"
							onClick={() => setEditing(true)}
						>
							<Icon name="pencil" className="size-4" />
						</button>
					</li>
				</>
			)}
		</ul>
	);
}
