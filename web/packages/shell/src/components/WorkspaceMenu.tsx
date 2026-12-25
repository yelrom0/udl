/**
 * Which workspace this page is showing, and the menu to choose another one. It appears only
 * when the signed-in person may open more than one workspace; choosing one goes to the same
 * page in that workspace and remembers it for next time.
 */

import { useEffect, useRef, useState } from "react";
import { preferences } from "../stores/preferences";
import { basePath, currentWorkspace, workspacePath } from "../workspace";

export function WorkspaceMenu({
	navigate = (url: string) => window.location.assign(url),
	className = "",
}: {
	readonly navigate?: (url: string) => void;
	readonly className?: string;
}): React.ReactElement | null {
	const [names, setNames] = useState<string[] | null>(null);
	const [open, setOpen] = useState(false);
	const container = useRef<HTMLDivElement>(null);
	const current = currentWorkspace();

	useEffect(() => {
		let active = true;
		void (async () => {
			try {
				const answer = await fetch("/session/workspaces", {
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

	useEffect(() => {
		if (!open) {
			return;
		}
		const onKey = (event: KeyboardEvent) => {
			if (event.key === "Escape") {
				setOpen(false);
			}
		};
		const onPointer = (event: MouseEvent) => {
			if (container.current !== null && !container.current.contains(event.target as Node)) {
				setOpen(false);
			}
		};
		window.addEventListener("keydown", onKey);
		window.addEventListener("mousedown", onPointer);
		return () => {
			window.removeEventListener("keydown", onKey);
			window.removeEventListener("mousedown", onPointer);
		};
	}, [open]);

	if (names === null) {
		return null;
	}
	const available = names.includes(current);
	if (available && names.length <= 1) {
		return null;
	}
	const choose = async (name: string): Promise<void> => {
		setOpen(false);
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
		<div ref={container} className={`dropdown dropdown-end relative ${className}`}>
			<button
				type="button"
				className="btn btn-ghost btn-sm max-w-28 truncate sm:max-w-40"
				aria-label={`Workspace: ${current}`}
				aria-expanded={open}
				title={current}
				onClick={() => setOpen(!open)}
			>
				{current}
			</button>
			{!available && (
				<div
					role="alert"
					className="absolute left-0 top-full z-50 mt-1 w-72 rounded-box bg-base-200 p-2 text-sm shadow"
				>
					The workspace “{current}” is not available. Choose another workspace.
				</div>
			)}
			{open && names.length > 0 && (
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
			)}
		</div>
	);
}
