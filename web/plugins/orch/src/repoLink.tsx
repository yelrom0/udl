/** A repository's GitHub home, as a link from the headline of a task, a feature or a question
 * (45.22), read from the project's repositories. */

import type { UIContext } from "@udl/ui-sdk";
import { made, type Read, shape, some, text } from "@udl/ui-sdk/read";
import { useEffect, useState } from "react";

/** One repository of a project: its name within it and its GitHub slug. */
const Repo = made(shape({ name: text, github: text }), (repo) =>
	repo.name === "" || repo.github === "" ? null : repo,
);
export type RepoOption = NonNullable<Read<typeof Repo>>;

/** What `orch_get_project` says of its repositories. */
const ProjectRepos = shape({ repos: some(Repo) });

const loads = new WeakMap<UIContext, Map<string, Promise<readonly RepoOption[]>>>();

function loadRepos(ctx: UIContext, project: string): Promise<readonly RepoOption[]> {
	let byProject = loads.get(ctx);
	if (byProject === undefined) {
		byProject = new Map();
		loads.set(ctx, byProject);
	}
	const known = byProject.get(project);
	if (known !== undefined) {
		return known;
	}
	const loading = ctx
		.call("orch_get_project", { name: project })
		.then((answer) => ProjectRepos.parse(answer).repos)
		.catch(() => {
			byProject.delete(project);
			return [];
		});
	byProject.set(project, loading);
	return loading;
}

/** The repositories of `project`, read once per page context. */
export function useProjectRepos(
	ctx: UIContext | undefined,
	project: string,
): readonly RepoOption[] {
	const [repos, setRepos] = useState<readonly RepoOption[]>([]);
	useEffect(() => {
		if (ctx === undefined || project === "") {
			setRepos([]);
			return;
		}
		let alive = true;
		void loadRepos(ctx, project).then((found) => {
			if (alive) {
				setRepos(found);
			}
		});
		return () => {
			alive = false;
		};
	}, [ctx, project]);
	return repos;
}

/** What `<RepoLink>` is given: the page's context and project, and the task's own repo. */
export interface RepoLinkProps {
	readonly ctx?: UIContext | undefined;
	readonly project?: string | undefined;
	/** The task's repo name within the project (or its GitHub slug), when it has one. */
	readonly repo?: string | undefined;
}

/**
 * A repository as a link to its GitHub page: the task's own repo when it names one, the
 * project's only repo when it has one, and nothing when there is no repo to show.
 */
export function RepoLink({ ctx, project, repo }: RepoLinkProps) {
	const repos = useProjectRepos(ctx, project ?? "");
	const slug = repo?.includes("/") ? repo : "";
	if (slug !== "") {
		return (
			<a
				className="link link-hover font-mono text-xs"
				href={`https://github.com/${slug}`}
				rel="noopener noreferrer"
				target="_blank"
			>
				{slug}
			</a>
		);
	}
	const named =
		repo !== undefined && repo !== ""
			? (repos.find(
					(one) => one.name === repo || one.github.toLowerCase() === repo.toLowerCase(),
				) ?? null)
			: repos.length === 1
				? (repos[0] ?? null)
				: null;
	if (named === null) {
		return null;
	}
	return (
		<a
			className="link link-hover font-mono text-xs"
			href={`https://github.com/${named.github}`}
			rel="noopener noreferrer"
			target="_blank"
		>
			{named.github}
		</a>
	);
}
