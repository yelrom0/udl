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
	loadProjectList,
	needsProject,
	type ProjectOption,
	projectQuery,
	routeOfPath,
	useProjectList,
	useSelectedProject,
} from "./stores/project";
import { pagePath } from "./workspace";

/** The query fields that belong to the page rather than to one project: they stay when the
 * project changes. `feature`, `day`, `session` and anything else belong to a project and go. */
const PAGE_PARAMS = ["q", "text", "state", "since"] as const;

/** The page's path with its own filters kept and `project` set to `name` (or left out when the
 * workspace has no choice of projects). */
function withProject(path: string, name: string): string {
	const current = new URL(window.location.href).searchParams;
	const kept = new URLSearchParams();
	for (const [field, value] of current) {
		if ((PAGE_PARAMS as readonly string[]).includes(field)) {
			kept.append(field, value);
		}
	}
	if (projectQuery(name) !== "") {
		kept.set("project", name);
	}
	const said = kept.toString();
	return said === "" ? path : `${path}?${said}`;
}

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
	const list = useProjectList(ctx, true);
	const projects = list.projects;
	const failed = list.error !== null && projects.length === 0;
	const [open, setOpen] = useState(false);
	const [query, setQuery] = useState("");
	const [active, setActive] = useState(0);
	const root = useRef<HTMLDivElement>(null);
	const field = useRef<HTMLInputElement>(null);
	const button = useRef<HTMLButtonElement>(null);
	const activeRow = useRef<HTMLButtonElement | null>(null);

	useEffect(() => {
		if (open) {
			void loadProjectList(ctx, true);
		}
	}, [ctx, open]);

	useEffect(() => {
		const onAsk = (event: Event) => {
			const detail = (event as CustomEvent<{ plugin?: string; to?: string }>).detail;
			if (detail.plugin !== "orch" || selected === "") {
				return;
			}
			const to = detail.to ?? "";
			const project = selected;
			const ask = (name: string, body: Record<string, string>) => {
				void ctx.call(name, body).catch(() => undefined);
			};
			if (to.endsWith("/board")) {
				for (const name of [
					"orch_list_features",
					"orch_list_tasks",
					"orch_list_agents",
					"orch_suggest",
					"orch_merge_list",
					"orch_progress",
				]) {
					ask(name, { project });
				}
			} else if (to.endsWith("/progress")) {
				ask("orch_progress", { project });
			} else if (to.endsWith("/agents")) {
				ask("orch_list_agents", {});
			} else if (to.endsWith("/inbox") || to.endsWith("/merge") || to.endsWith("/actions")) {
				ask("orch_inbox", { project });
			}
		};
		window.addEventListener("udl:prefetch", onAsk);
		return () => {
			window.removeEventListener("udl:prefetch", onAsk);
		};
	}, [ctx, selected]);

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
			ctx.navigate?.(withProject(path, name));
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
