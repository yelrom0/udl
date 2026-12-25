/**
 * The project menu in udl's header (45.12): a button with the current project's name that opens
 * a searchable list of the projects the person may see. With one project there is nothing to
 * choose and it draws nothing. Choosing on a page that needs a project opens that page for the
 * new project; on any other page it only keeps the choice for the next page that needs one.
 */

import type { HeaderProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useMemo, useRef, useState } from "react";
import {
	chooseProject,
	needsProject,
	type ProjectOption,
	projectQuery,
	projectsOf,
	routeOfPath,
	setProjectCount,
	useSelectedProject,
} from "./stores/project";
import { pagePath } from "./workspace";

/** The project named in the address, if any. */
function addressProject(): string {
	try {
		return (new URL(window.location.href).searchParams.get("project") ?? "").trim();
	} catch {
		return "";
	}
}

/** Whether the project search finds `one` for `query` (its name and title, any case). */
function fits(one: ProjectOption, query: string): boolean {
	const asked = query.trim().toLowerCase();
	if (asked === "") {
		return true;
	}
	return one.name.toLowerCase().includes(asked) || one.title.toLowerCase().includes(asked);
}

export const ProjectMenu: Component<HeaderProps> = ({ ctx }) => {
	const selected = useSelectedProject();
	const [projects, setProjects] = useState<readonly ProjectOption[]>([]);
	const [failed, setFailed] = useState(false);
	const [open, setOpen] = useState(false);
	const [query, setQuery] = useState("");
	const [active, setActive] = useState(0);
	const loaded = useRef(false);
	const root = useRef<HTMLDivElement>(null);
	const field = useRef<HTMLInputElement>(null);
	const button = useRef<HTMLButtonElement>(null);
	const activeRow = useRef<HTMLButtonElement | null>(null);

	useEffect(() => {
		let live = true;
		void (async () => {
			try {
				const answer = await ctx.call("orch_list_projects", {});
				if (live) {
					const listed = projectsOf(answer);
					setProjects(listed);
					setProjectCount(listed.length);
					setFailed(false);
					loaded.current = true;
				}
			} catch {
				if (live && !loaded.current) {
					setFailed(true);
				}
			}
		})();
		return () => {
			live = false;
		};
	}, [ctx]);

	useEffect(() => {
		if (!open) {
			return;
		}
		let live = true;
		void (async () => {
			try {
				const answer = await ctx.call("orch_list_projects", {});
				if (live) {
					const listed = projectsOf(answer);
					setProjects(listed);
					setProjectCount(listed.length);
					setFailed(false);
					loaded.current = true;
				}
			} catch {
				if (live && !loaded.current) {
					setFailed(true);
				}
			}
		})();
		return () => {
			live = false;
		};
	}, [ctx, open]);

	useEffect(() => {
		if (open && active >= 0) {
			activeRow.current?.scrollIntoView?.({ block: "nearest" });
		}
	}, [active, open]);

	const path = pagePath();
	const route = routeOfPath(path);
	const pageNeedsProject = route !== "" && needsProject(route);
	const inAddress = addressProject();
	const addressKnown = inAddress === "" || projects.some((one) => one.name === inAddress);
	const chosen = projects.find((one) => one.name === selected)?.name ?? projects[0]?.name ?? "";
	const current = !pageNeedsProject
		? chosen
		: !addressKnown
			? ""
			: (projects.find((one) => one.name === inAddress)?.name ?? chosen);
	const label = current === "" ? "Choose a project" : current;
	const matching = useMemo(() => projects.filter((one) => fits(one, query)), [projects, query]);

	useEffect(() => {
		if (!open) {
			return;
		}
		setActive(0);
		field.current?.focus();
		const outside = (event: Event): void => {
			if (root.current !== null && !event.composedPath().includes(root.current)) {
				setOpen(false);
			}
		};
		document.addEventListener("mousedown", outside);
		return () => {
			document.removeEventListener("mousedown", outside);
		};
	}, [open]);

	const close = (): void => {
		setOpen(false);
		setQuery("");
		button.current?.focus();
	};

	const pick = (name: string): void => {
		chooseProject(name);
		setOpen(false);
		setQuery("");
		if (pageNeedsProject) {
			ctx.navigate?.(`${path}${projectQuery(name)}`);
		}
	};

	if (failed || projects.length <= 1 || (current === "" && inAddress === "")) {
		return null;
	}

	return (
		<div ref={root} className="dropdown dropdown-start">
			<button
				ref={button}
				type="button"
				className="btn btn-sm btn-ghost max-w-32 gap-0.5 px-2 sm:max-w-44"
				aria-haspopup="listbox"
				aria-expanded={open}
				title={label}
				onClick={() => {
					if (open) {
						close();
					} else {
						setOpen(true);
					}
				}}
			>
				<span className="truncate">{label}</span>
				<span aria-hidden="true">▾</span>
			</button>
			{open && (
				<div className="menu dropdown-content bg-base-200 rounded-box z-20 mt-2 w-72 p-2 shadow">
					<input
						ref={field}
						type="search"
						role="combobox"
						aria-label="Search projects"
						aria-controls="project-menu-list"
						aria-expanded="true"
						aria-activedescendant={matching.length > 0 ? `project-option-${active}` : undefined}
						aria-autocomplete="list"
						className="input input-sm input-bordered mb-1 w-full"
						placeholder="Search projects"
						value={query}
						onChange={(event) => {
							setQuery(event.target.value);
							setActive(0);
						}}
						onKeyDown={(event) => {
							if (event.key === "ArrowDown") {
								event.preventDefault();
								setActive((at) => Math.min(at + 1, Math.max(matching.length - 1, 0)));
							} else if (event.key === "ArrowUp") {
								event.preventDefault();
								setActive((at) => Math.max(at - 1, 0));
							} else if (event.key === "Enter") {
								event.preventDefault();
								const chosen = matching[active];
								if (chosen !== undefined) {
									pick(chosen.name);
								}
							} else if (event.key === "Escape") {
								event.preventDefault();
								close();
							}
						}}
					/>
					{matching.length === 0 ? (
						<p className="px-2 py-1 text-sm opacity-70">No project found</p>
					) : (
						<div
							id="project-menu-list"
							role="listbox"
							aria-label="Projects"
							className="max-h-72 overflow-y-auto"
						>
							{matching.map((one, index) => (
								<div key={one.name}>
									<button
										ref={(node) => {
											if (index === active) {
												activeRow.current = node;
											}
										}}
										id={`project-option-${index}`}
										type="button"
										role="option"
										aria-selected={one.name === current}
										className={index === active ? "active" : undefined}
										onMouseEnter={() => {
											setActive(index);
										}}
										onClick={() => {
											pick(one.name);
										}}
									>
										<span>{one.title}</span>
										{one.title !== one.name && (
											<span className="text-xs opacity-60">{one.name}</span>
										)}
									</button>
								</div>
							))}
						</div>
					)}
				</div>
			)}
		</div>
	);
};
