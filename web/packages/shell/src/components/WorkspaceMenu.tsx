/**
 * Which workspace this page is showing, and the menu to choose another one. It appears only
 * when the signed-in person may open more than one workspace; choosing one goes to the same
 * page in that workspace and remembers it for next time.
 */

import { useEffect, useState } from "react";
import { preferences } from "../stores/preferences";
import { basePath, currentWorkspace, workspaceFetch, workspacePath } from "../workspace";

export function WorkspaceMenu({
	navigate = (url: string) => window.location.assign(url),
}: {
	readonly navigate?: (url: string) => void;
}): React.ReactElement | null {
	const [names, setNames] = useState<string[]>([]);
	const current = currentWorkspace();

	useEffect(() => {
		let active = true;
		void (async () => {
			try {
				const answer = await workspaceFetch("/session/workspaces", {
					credentials: "same-origin",
				});
				if (!answer.ok) {
					return;
				}
				const body: unknown = await answer.json();
				if (
					active &&
					typeof body === "object" &&
					body !== null &&
					"workspaces" in body &&
					Array.isArray(body.workspaces)
				) {
					setNames(body.workspaces.filter((one): one is string => typeof one === "string"));
				}
			} catch {
				// (No menu when the list cannot be read: the page still shows its workspace.)
			}
		})();
		return () => {
			active = false;
		};
	}, []);

	if (names.length <= 1) {
		return null;
	}
	const choose = async (name: string): Promise<void> => {
		try {
			await preferences.getState().set("workspace", { name });
		} catch {
			// (The choice still works when the preference cannot be kept.)
		}
		const here = window.location.pathname;
		const base = basePath();
		const withoutBase = here.startsWith(base) ? here.slice(base.length) : here;
		const path = withoutBase === "" ? "/" : withoutBase;
		navigate(`${workspacePath(name, path)}${window.location.search}${window.location.hash}`);
	};

	return (
		<details className="dropdown dropdown-end" data-testid="workspace-menu">
			<summary
				className="btn btn-ghost btn-sm max-w-28 truncate sm:max-w-40"
				aria-label={`Workspace: ${current}`}
				title={current}
			>
				{current}
			</summary>
			<ul className="menu dropdown-content z-50 mt-1 w-48 rounded-box bg-base-100 p-1 shadow">
				{names.map((name) => (
					<li key={name}>
						<button
							type="button"
							className={name === current ? "active" : undefined}
							aria-current={name === current ? "true" : undefined}
							onClick={() => void choose(name)}
						>
							{name}
						</button>
					</li>
				))}
			</ul>
		</details>
	);
}
