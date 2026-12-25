import type { JsonObject, JsonValue, RouteProps, UIContext } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useCallback, useEffect, useState } from "react";
import { pageCrumbs } from "../crumbs";
import { ago } from "../inbox/ago";
import { asArray, asFlag, asObject, asText, messageOf } from "../json";
import { Page, Said } from "../page";

/** One guard, as the page reads it from `orch_list_guards`. */
interface GuardView {
	readonly command: readonly string[];
	readonly title: string;
	readonly on: "push" | "request";
	readonly required: boolean;
	readonly enabled: boolean;
	readonly paths: readonly string[];
	readonly step: number;
	readonly within: number | null;
	readonly memory: number | null;
	readonly env: Readonly<Record<string, string>>;
	readonly run_in: "host";
}

interface LastView {
	readonly state: string;
	readonly when: string | null;
	readonly seconds: number | null;
	readonly task: string | null;
}

interface AnswerView {
	readonly project: string;
	readonly repo: string | null;
	readonly guards: Readonly<Record<string, GuardView | "off">>;
	readonly defaults: Readonly<Record<string, GuardView>>;
	readonly defaultsProblem: string | null;
	readonly last: Readonly<Record<string, LastView>>;
	readonly mayChange: boolean;
}

interface RepoInfo {
	readonly name: string;
	readonly title: string;
}

interface RepoView {
	readonly repo: RepoInfo;
	readonly answer: AnswerView;
}

/** A guard form, with what was typed kept as strings until it is saved. */
interface Draft {
	readonly repo: string | null;
	readonly original: string | null;
	name: string;
	title: string;
	command: string;
	on: "push" | "request";
	required: boolean;
	enabled: boolean;
	step: string;
	within: string;
	memory: string;
	paths: string;
	env: string;
}

function guardOf(value: JsonValue | undefined): GuardView | null {
	const one = asObject(value);
	const command = asArray(one.command)
		.map((part) => asText(part))
		.filter((part) => part !== "");
	if (command.length === 0) {
		return null;
	}
	const env: Record<string, string> = {};
	for (const [key, item] of Object.entries(asObject(one.env))) {
		env[key] = asText(item);
	}
	return {
		command,
		title: asText(one.title),
		on: asText(one.on) === "request" ? "request" : "push",
		required: asFlag(one.required ?? true),
		enabled: asFlag(one.enabled ?? true),
		paths: asArray(one.paths)
			.map((part) => asText(part))
			.filter((part) => part !== ""),
		step: typeof one.step === "number" ? one.step : 1,
		within: typeof one.within === "number" ? one.within : null,
		memory: typeof one.memory === "number" ? one.memory : null,
		env,
		run_in: "host",
	};
}

function lastOf(value: JsonValue | undefined): LastView | null {
	const one = asObject(value);
	const state = asText(one.state);
	if (state === "") {
		return null;
	}
	return {
		state,
		when: asText(one.when) || null,
		seconds: typeof one.seconds === "number" ? one.seconds : null,
		task: asText(one.task) || null,
	};
}

function answerOf(value: JsonValue | undefined): AnswerView {
	const one = asObject(value);
	const guards: Record<string, GuardView | "off"> = {};
	for (const [name, raw] of Object.entries(asObject(one.guards))) {
		if (raw === "off") {
			guards[name] = "off";
			continue;
		}
		const guard = guardOf(raw);
		if (guard !== null) {
			guards[name] = guard;
		}
	}
	const defaults: Record<string, GuardView> = {};
	for (const [name, raw] of Object.entries(asObject(one.defaults))) {
		const guard = guardOf(raw);
		if (guard !== null) {
			defaults[name] = guard;
		}
	}
	const last: Record<string, LastView> = {};
	for (const [name, raw] of Object.entries(asObject(one.last))) {
		const found = lastOf(raw);
		if (found !== null) {
			last[name] = found;
		}
	}
	return {
		project: asText(one.project),
		repo: asText(one.repo) || null,
		guards,
		defaults,
		defaultsProblem: asText(one.defaults_problem) || null,
		last,
		mayChange: one.may_change !== false,
	};
}

function draftOf(repo: string | null, name: string | null, guard: GuardView | null): Draft {
	return {
		repo,
		original: name,
		name: name ?? "",
		title: guard?.title ?? "",
		command: guard?.command.join(" ") ?? "",
		on: guard?.on ?? "push",
		required: guard?.required ?? true,
		enabled: guard?.enabled ?? true,
		step: String(guard?.step ?? 1),
		within: guard?.within === null || guard?.within === undefined ? "" : String(guard.within),
		memory: guard?.memory === null || guard?.memory === undefined ? "" : String(guard.memory),
		paths: guard?.paths.join(", ") ?? "",
		env: Object.entries(guard?.env ?? {})
			.map(([key, value]) => `${key}=${value}`)
			.join("\n"),
	};
}

function guardBody(draft: Draft): JsonObject {
	const env: Record<string, string> = {};
	for (const line of draft.env.split("\n")) {
		const trimmed = line.trim();
		if (trimmed === "") {
			continue;
		}
		const at = trimmed.indexOf("=");
		if (at > 0) {
			env[trimmed.slice(0, at).trim()] = trimmed.slice(at + 1).trim();
		}
	}
	const body: JsonObject = {
		command: draft.command.split(/\s+/).filter((part) => part !== ""),
		title: draft.title,
		on: draft.on,
		required: draft.required,
		enabled: draft.enabled,
		step: Number(draft.step) || 1,
		paths: draft.paths
			.split(/[,\n]/)
			.map((part) => part.trim())
			.filter((part) => part !== ""),
		env,
		run_in: "host",
	};
	if (draft.within.trim() !== "") {
		body.within = Number(draft.within);
	}
	if (draft.memory.trim() !== "") {
		body.memory = Number(draft.memory);
	}
	return body;
}

function guardJson(guard: GuardView): JsonObject {
	return {
		command: [...guard.command],
		title: guard.title,
		on: guard.on,
		required: guard.required,
		enabled: guard.enabled,
		paths: [...guard.paths],
		step: guard.step,
		within: guard.within,
		memory: guard.memory,
		env: { ...guard.env },
		run_in: guard.run_in,
	};
}

function sameGuard(a: GuardView | "off" | undefined, b: GuardView): boolean {
	if (a === undefined || a === "off") {
		return false;
	}
	return JSON.stringify(a) === JSON.stringify(b);
}

function LastResult({ last }: { readonly last: LastView | undefined }) {
	if (last === undefined) {
		return <span className="text-xs opacity-60">never ran</span>;
	}
	const parts = [last.state];
	if (last.seconds !== null) {
		parts.push(`${last.seconds}s`);
	}
	if (last.task !== null) {
		parts.push(last.task);
	}
	return (
		<span className="text-xs opacity-70">
			{parts.join(" · ")}
			{last.when !== null && ` · ${ago(last.when)}`}
		</span>
	);
}

function GuardRow({
	ctx,
	project,
	name,
	guard,
	inherited,
	last,
	repo,
	mayChange,
	defaultGuard,
	onEdit,
	reload,
}: {
	readonly ctx: UIContext;
	readonly project: string;
	readonly name: string;
	readonly guard: GuardView | "off";
	readonly inherited: GuardView | null;
	readonly last: LastView | undefined;
	readonly repo: string | null;
	readonly mayChange: boolean;
	readonly defaultGuard: GuardView | null;
	readonly onEdit: (draft: Draft) => void;
	readonly reload: () => Promise<void>;
}) {
	const effective = guard === "off" ? inherited : guard;
	const shown = effective ?? inherited;
	const title = shown?.title || name;
	const [busy, setBusy] = useState(false);
	const run = async (work: () => Promise<unknown>) => {
		setBusy(true);
		try {
			await work();
			await reload();
		} catch (error) {
			ctx.toast(messageOf(error), "error");
		} finally {
			setBusy(false);
		}
	};
	return (
		<li className="flex flex-col gap-1 rounded-lg border border-base-content/15 p-2">
			<div className="flex flex-wrap items-center gap-2">
				{mayChange && (
					<button
						aria-label={`Switch ${name} ${effective?.enabled === false ? "on" : "off"}`}
						className="btn btn-xs btn-ghost"
						disabled={busy}
						onClick={() => {
							void run(async () => {
								if (repo === null) {
									if (shown === null) {
										return;
									}
									await ctx.call("orch_set_guard", {
										project,
										name,
										guard: { ...guardJson(shown), enabled: !shown.enabled },
									});
									return;
								}
								if (guard === "off") {
									await ctx.call("orch_remove_guard", { project, repo, name });
									return;
								}
								if (inherited !== null) {
									await ctx.call("orch_set_guard", {
										project,
										repo,
										name,
										guard: "off",
									});
									return;
								}
								await ctx.call("orch_set_guard", {
									project,
									repo,
									name,
									guard: { ...guardJson(guard), enabled: !guard.enabled },
								});
							});
						}}
						type="button"
					>
						{effective?.enabled === false ? "off" : "on"}
					</button>
				)}
				<span className="font-medium">{title}</span>
				<span className="text-xs opacity-70">
					{shown?.on === "request" ? "when asked for" : "before each push"}
				</span>
				{shown?.required === false && (
					<span className="badge badge-ghost badge-xs">not required</span>
				)}
				{inherited !== null && guard !== "off" && (
					<span className="badge badge-ghost badge-xs">from project</span>
				)}
				{shown?.within !== null && shown?.within !== undefined && (
					<span className="text-xs opacity-60">{`limit ${shown.within} min`}</span>
				)}
				<LastResult last={last} />
				{mayChange && shown !== null && shown !== undefined && (
					<>
						<button
							className="btn btn-xs btn-ghost"
							disabled={busy}
							onClick={() => {
								onEdit(draftOf(repo, name, shown));
							}}
							type="button"
						>
							Edit
						</button>
						<button
							aria-label={`Remove ${name}`}
							className="btn btn-xs btn-ghost"
							disabled={busy}
							onClick={() => {
								void (async () => {
									if (!(await ctx.confirm(`Remove guard ${name}?`))) {
										return;
									}
									await run(() =>
										ctx.call("orch_remove_guard", {
											project,
											...(repo === null ? {} : { repo }),
											name,
										}),
									);
								})();
							}}
							type="button"
						>
							Remove
						</button>
						{defaultGuard !== null && !sameGuard(guard, defaultGuard) && (
							<button
								aria-label={`Back to the default ${name}`}
								className="btn btn-xs btn-ghost"
								disabled={busy}
								onClick={() => {
									void run(() =>
										ctx.call("orch_set_guard", {
											project,
											...(repo === null ? {} : { repo }),
											name,
											guard: guardJson(defaultGuard),
										}),
									);
								}}
								type="button"
							>
								Back to the default
							</button>
						)}
					</>
				)}
			</div>
			{shown !== null && shown !== undefined && (
				<code className="text-xs opacity-70">{shown.command.join(" ")}</code>
			)}
		</li>
	);
}

/** The Guards settings page (62.4): the project's guards, then each repo's. */
export const GuardsPage: Component<RouteProps> = ({ ctx, search }) => {
	const [projects, setProjects] = useState<readonly string[] | null>(null);
	const [project, setProject] = useState(search.project ?? "");
	const [projectAnswer, setProjectAnswer] = useState<AnswerView | null>(null);
	const [repoViews, setRepoViews] = useState<readonly RepoView[]>([]);
	const [error, setError] = useState<string | null>(null);
	const [draft, setDraft] = useState<Draft | null>(null);
	const [formError, setFormError] = useState<string | null>(null);

	useEffect(() => {
		void (async () => {
			try {
				const listed = await ctx.call("orch_list_projects", {});
				const names = asArray(asObject(listed).projects)
					.map((one) => asText(asObject(one).name))
					.filter((name) => name !== "");
				setProjects(names);
				if (search.project !== undefined && search.project !== "") {
					setProject(search.project);
				} else if (names.length === 1) {
					setProject(names[0] ?? "");
				}
			} catch (caught) {
				setError(messageOf(caught));
			}
		})();
	}, [ctx, search.project]);

	const load = useCallback(async () => {
		if (project === "") {
			return;
		}
		try {
			const info = await ctx.call("orch_get_project", { name: project });
			const repoList = asArray(asObject(info).repos).map((one) => ({
				name: asText(asObject(one).name),
				title: asText(asObject(one).title) || asText(asObject(one).name),
			}));
			const own = answerOf(await ctx.call("orch_list_guards", { project }));
			setProjectAnswer(own);
			const views: RepoView[] = [];
			for (const repo of repoList) {
				const answer = answerOf(
					await ctx.call("orch_list_guards", { project, repo: repo.name, defaults: true }),
				);
				views.push({ repo, answer });
			}
			setRepoViews(views);
			setError(null);
		} catch (caught) {
			setError(messageOf(caught));
		}
	}, [ctx, project]);

	useEffect(() => {
		void load();
	}, [load]);

	const mayChange = projectAnswer?.mayChange !== false;

	const save = async () => {
		if (draft === null) {
			return;
		}
		setFormError(null);
		try {
			await ctx.call("orch_set_guard", {
				project,
				...(draft.repo === null ? {} : { repo: draft.repo }),
				name: draft.name.trim(),
				guard: guardBody(draft),
			});
			setDraft(null);
			await load();
		} catch (caught) {
			setFormError(messageOf(caught));
		}
	};

	if (error !== null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Guards")} title="Guards">
				<p className="text-error" role="alert">
					{error}
				</p>
			</Page>
		);
	}
	if (projects === null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Guards")} title="Guards">
				<Said>Reading the guards…</Said>
			</Page>
		);
	}
	if (project === "") {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Guards")} title="Guards">
				<label className="flex items-center gap-2">
					<span>Project</span>
					<select
						aria-label="Project"
						onChange={(event) => {
							setProject(event.target.value);
						}}
						value={project}
					>
						<option value="">Choose a project</option>
						{projects.map((name) => (
							<option key={name} value={name}>
								{name}
							</option>
						))}
					</select>
				</label>
			</Page>
		);
	}
	if (projectAnswer === null) {
		return (
			<Page ctx={ctx} crumbs={pageCrumbs("Guards")} title="Guards">
				<Said>Reading the guards…</Said>
			</Page>
		);
	}

	const projectRows = Object.entries(projectAnswer.guards);
	return (
		<Page ctx={ctx} crumbs={pageCrumbs("Guards")} title="Guards">
			<Said>What checks a push before it goes, and what runs when asked for.</Said>
			{projects.length > 1 && (
				<label className="flex items-center gap-2">
					<span>Project</span>
					<select
						aria-label="Project"
						onChange={(event) => {
							setProject(event.target.value);
						}}
						value={project}
					>
						{projects.map((name) => (
							<option key={name} value={name}>
								{name}
							</option>
						))}
					</select>
				</label>
			)}
			{draft !== null && (
				<form
					className="flex flex-col gap-2 rounded-lg border border-base-content/20 p-3"
					onSubmit={(event) => {
						event.preventDefault();
						void save();
					}}
				>
					{formError !== null && (
						<p className="text-error" role="alert">
							{formError}
						</p>
					)}
					<h2 className="font-semibold">
						{draft.original === null ? "Add guard" : `Edit ${draft.original}`}
					</h2>
					<label className="flex flex-col gap-1">
						<span>Name</span>
						<input
							className="input input-sm input-bordered"
							disabled={draft.original !== null}
							onChange={(event) => {
								setDraft({ ...draft, name: event.target.value });
							}}
							value={draft.name}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Title</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								setDraft({ ...draft, title: event.target.value });
							}}
							value={draft.title}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Command</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								setDraft({ ...draft, command: event.target.value });
							}}
							value={draft.command}
						/>
					</label>
					<label className="flex items-center gap-2">
						<span>When it runs</span>
						<select
							aria-label="When it runs"
							onChange={(event) => {
								setDraft({ ...draft, on: event.target.value === "request" ? "request" : "push" });
							}}
							value={draft.on}
						>
							<option value="push">Before each push</option>
							<option value="request">When asked for</option>
						</select>
					</label>
					<label className="flex items-center gap-2">
						<input
							checked={draft.required}
							onChange={(event) => {
								setDraft({ ...draft, required: event.target.checked });
							}}
							type="checkbox"
						/>
						<span>Required</span>
					</label>
					<label className="flex flex-col gap-1">
						<span>Step</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								setDraft({ ...draft, step: event.target.value });
							}}
							value={draft.step}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Limit (minutes)</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								setDraft({ ...draft, within: event.target.value });
							}}
							value={draft.within}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Memory (bytes)</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								setDraft({ ...draft, memory: event.target.value });
							}}
							value={draft.memory}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Paths</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								setDraft({ ...draft, paths: event.target.value });
							}}
							value={draft.paths}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Environment (KEY=VALUE, one a line)</span>
						<textarea
							className="textarea textarea-bordered textarea-sm"
							onChange={(event) => {
								setDraft({ ...draft, env: event.target.value });
							}}
							value={draft.env}
						/>
					</label>
					<div className="flex gap-2">
						<button className="btn btn-sm btn-primary" type="submit">
							Save guard
						</button>
						<button
							className="btn btn-sm btn-ghost"
							onClick={() => {
								setDraft(null);
								setFormError(null);
							}}
							type="button"
						>
							Cancel
						</button>
					</div>
				</form>
			)}
			<section className="flex flex-col gap-2">
				<h2 className="text-lg font-semibold">For every repo of this project</h2>
				{mayChange && (
					<button
						className="btn btn-sm btn-ghost self-start"
						onClick={() => {
							setFormError(null);
							setDraft(draftOf(null, null, null));
						}}
						type="button"
					>
						Add guard
					</button>
				)}
				<ul className="flex flex-col gap-2">
					{projectRows.map(([name, guard]) => (
						<GuardRow
							ctx={ctx}
							project={project}
							defaultGuard={null}
							guard={guard}
							inherited={null}
							key={name}
							last={projectAnswer.last[name]}
							mayChange={mayChange}
							name={name}
							onEdit={(one) => {
								setFormError(null);
								setDraft(one);
							}}
							reload={load}
							repo={null}
						/>
					))}
				</ul>
			</section>
			{repoViews.map(({ repo, answer }) => {
				const names = [
					...new Set([...Object.keys(projectAnswer.guards), ...Object.keys(answer.guards)]),
				];
				const defaultNames = Object.keys(answer.defaults);
				return (
					<section aria-label={repo.name} className="flex flex-col gap-2" key={repo.name}>
						<h2 className="text-lg font-semibold">{repo.title}</h2>
						{answer.defaultsProblem !== null && (
							<p className="text-xs opacity-70">{answer.defaultsProblem}</p>
						)}
						{mayChange && defaultNames.length > 0 && Object.keys(answer.guards).length === 0 && (
							<div className="flex flex-wrap items-center gap-2 rounded-lg border border-dashed border-base-content/20 p-2">
								<span>udl suggests these for this repo</span>
								{defaultNames.map((name) => {
									const one = answer.defaults[name];
									return one === undefined ? null : (
										<span className="badge badge-ghost" key={name}>
											{one.title || name}
										</span>
									);
								})}
								<button
									className="btn btn-xs btn-primary"
									onClick={() => {
										void (async () => {
											try {
												for (const name of defaultNames) {
													const one = answer.defaults[name];
													if (one === undefined) {
														continue;
													}
													await ctx.call("orch_set_guard", {
														project,
														repo: repo.name,
														name,
														guard: guardJson(one),
													});
												}
												await load();
											} catch (caught) {
												ctx.toast(messageOf(caught), "error");
											}
										})();
									}}
									type="button"
								>
									Use these
								</button>
							</div>
						)}
						{mayChange && (
							<button
								aria-label={`Add guard to ${repo.name}`}
								className="btn btn-sm btn-ghost self-start"
								onClick={() => {
									setFormError(null);
									setDraft(draftOf(repo.name, null, null));
								}}
								type="button"
							>
								Add guard to {repo.name}
							</button>
						)}
						<ul className="flex flex-col gap-2">
							{names.map((name) => {
								const own = answer.guards[name];
								const projectGuard = projectAnswer.guards[name];
								const inherited =
									projectGuard !== undefined && projectGuard !== "off" ? projectGuard : null;
								const guard: GuardView | "off" = own === undefined ? (inherited ?? "off") : own;
								return (
									<GuardRow
										ctx={ctx}
										project={project}
										defaultGuard={answer.defaults[name] ?? null}
										guard={own === undefined ? (inherited ?? "off") : guard}
										inherited={own === undefined ? inherited : null}
										key={name}
										last={answer.last[name] ?? projectAnswer.last[name]}
										mayChange={mayChange && answer.mayChange}
										name={name}
										onEdit={(one) => {
											setFormError(null);
											setDraft(one);
										}}
										reload={load}
										repo={repo.name}
									/>
								);
							})}
						</ul>
					</section>
				);
			})}
		</Page>
	);
};
