/**
 * The page this account starts on after signing in (45.9). It is a select over the pages this
 * person may open, settings pages and Account included, with Automatic first (today's rule).
 * The saved address is only compared with those pages and never followed as it stands: one
 * that is no longer among them shows Automatic and stays saved.
 */

import { cleanPath, settingsTitle, startPageOf } from "../people/nav";
import type { NavEntry } from "../plugins/registry";
import { preferences, usePreferences } from "../stores/preferences";

export function StartPageSelect({ pages }: { readonly pages: readonly NavEntry[] }) {
	const saved = startPageOf(usePreferences((state) => state.values.start_page));
	const unique = new Map<string, NavEntry>();
	for (const page of pages) {
		const path = cleanPath(page.to);
		if (!unique.has(path)) {
			unique.set(path, page);
		}
	}
	const options = [...unique.entries()];
	const chosen = saved !== null && unique.has(cleanPath(saved)) ? cleanPath(saved) : "";

	return (
		<label className="flex flex-col gap-1 text-sm">
			<span>Start page</span>
			<select
				className="select select-sm"
				value={chosen}
				onChange={(event) => {
					const value = event.target.value;
					if (value === "") {
						void preferences.getState().forget("start_page");
					} else {
						void preferences.getState().set("start_page", { to: value });
					}
				}}
			>
				<option value="">Automatic</option>
				{options.map(([path, page]) => (
					<option key={path} value={path}>
						{settingsTitle(page)}
					</option>
				))}
			</select>
		</label>
	);
}
