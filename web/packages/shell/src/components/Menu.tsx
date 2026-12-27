/**
 * The main menu (45.8): today's pages, cut by the hidden addresses kept in the `nav`
 * preference. Its Edit menu button turns every entry into a star; outside editing the hidden
 * entries sit behind a More button, with their live counts added up there so nothing waiting is
 * lost. The Settings entry is one of the entries and may be hidden too.
 */

import { Link } from "@tanstack/react-router";
import { Icon } from "@udl/ui";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { cleanPath, hiddenOf, type MenuEntry, menuEntries, menuOf } from "../people/nav";
import type { NavEntry } from "../plugins/registry";
import { preferences, usePreferences } from "../stores/preferences";
import { StartPageSelect } from "./StartPageSelect";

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

/** Pages asked for early (45.16), and when each was last asked: once per five seconds. */
const asked = new Map<string, number>();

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
	const timer = useRef<number | null>(null);
	const stop = () => {
		if (timer.current !== null) {
			window.clearTimeout(timer.current);
			timer.current = null;
		}
	};
	const ask = (touch: boolean) => {
		stop();
		if (touch) {
			return;
		}
		const key = `${page.plugin.name}:${page.to}`;
		timer.current = window.setTimeout(() => {
			timer.current = null;
			const now = Date.now();
			const last = asked.get(key);
			if (last !== undefined && now - last < 5000) {
				return;
			}
			asked.set(key, now);
			window.dispatchEvent(
				new CustomEvent("udl:prefetch", { detail: { plugin: page.plugin.name, to: page.to } }),
			);
		}, 80);
	};
	return (
		<li key={`${page.plugin.name}:${page.to}`}>
			<Link
				to={page.to}
				className={active}
				activeProps={{ className: "menu-active" }}
				onClick={onNavigate}
				onPointerEnter={(event) => ask(event.pointerType === "touch")}
				onPointerLeave={stop}
				onFocus={() => ask(false)}
				onBlur={stop}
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
	footer,
}: {
	readonly pages: readonly NavEntry[];
	readonly path: string;
	readonly settingsActive: boolean;
	readonly onNavigate: () => void;
	readonly footer?: ReactNode | undefined;
}) {
	const hidden = hiddenOf(usePreferences((state) => state.values.nav));
	const entries = menuEntries(pages);
	const view = menuOf(entries, hidden, path, settingsActive);
	const keyOf = (page: MenuEntry): string =>
		page.settingsEntry === true ? "settings" : cleanPath(page.to);
	const hiddenSet = new Set(hidden.map(cleanPath));
	const [editing, setEditing] = useState(false);
	const [moreOverride, setMoreOverride] = useState<{ path: string; open: boolean } | null>(null);
	const firstStar = useRef<HTMLButtonElement | null>(null);
	const editButton = useRef<HTMLButtonElement | null>(null);
	const wasEditing = useRef(false);

	useEffect(() => {
		if (editing) {
			firstStar.current?.focus();
		} else if (wasEditing.current) {
			editButton.current?.focus();
		}
		wasEditing.current = editing;
	}, [editing]);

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
		const key = keyOf(page);
		const next = hiddenSet.has(key)
			? hidden.filter((one) => cleanPath(one) !== key)
			: [...hidden, key];
		save(next);
	};

	const showAll = () => {
		const known = new Set(entries.map(keyOf));
		save(hidden.filter((one) => !known.has(cleanPath(one))));
	};

	const expanded =
		moreOverride !== null && moreOverride.path === path ? moreOverride.open : view.open;

	return (
		<div className="flex h-full w-56 flex-col bg-base-200">
			<ul className="menu min-h-0 w-full flex-1 flex-nowrap overflow-y-auto p-2">
				{editing ? (
					<>
						{entries.map((page, index) => {
							const key = keyOf(page);
							const on = !hiddenSet.has(key);
							return (
								<li key={`${page.plugin.name}:${page.to}`} className="flex items-center gap-2">
									<button
										ref={index === 0 ? firstStar : undefined}
										type="button"
										className="btn btn-ghost btn-square btn-sm"
										aria-pressed={on}
										aria-label={`${page.title} in the menu`}
										onClick={() => toggle(page)}
									>
										<span aria-hidden="true">{on ? "★" : "☆"}</span>
									</button>
									<span>{page.title}</span>
								</li>
							);
						})}
						<li className="px-2 py-1">
							<StartPageSelect pages={pages} />
						</li>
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
									onClick={() => setMoreOverride({ path, open: !expanded })}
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
								ref={editButton}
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
			{footer === undefined ? null : <div className="mt-auto">{footer}</div>}
		</div>
	);
}
