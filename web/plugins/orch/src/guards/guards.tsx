import type { JsonObject, JsonValue, RouteProps, UIContext } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useCallback, useEffect, useRef, useState } from "react";
import { pageCrumbs } from "../crumbs";
import { ago } from "../inbox/ago";
import { asArray, asFlag, asObject, asText, messageOf } from "../json";
import { Page, Said } from "../page";
import { parseCommand, quoteCommand } from "./shell";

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
	readonly run_in: "host" | "container";
	readonly image: string | null;
	readonly containerfile: string | null;
	readonly services: JsonObject;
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
	readonly answer: AnswerView | null;
	readonly error: string | null;
}

/** A guard form, with what was typed kept as strings until it is saved. */
interface Draft {
	readonly repo: string | null;
	readonly editing: string | null;
	readonly original: string | null;
	readonly fromProject: boolean;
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
	runIn: "host" | "container";
	image: string;
	containerfile: string;
	services: string;
}

function guardOf(value: JsonValue | undefined): GuardView | null {
	const one = asObject(value);
	const command = asArray(one.command)
		.map((part) => asText(part))
		.filter((part, _index, all) => all.length > 0 || part !== "");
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
		run_in: asText(one.run_in) === "container" ? "container" : "host",
		image: asText(one.image) || null,
		containerfile: asText(one.containerfile) || null,
		services: asObject(one.services),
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

function draftOf(
	repo: string | null,
	editing: string | null,
	guard: GuardView | null,
	fromProject = false,
): Draft {
	return {
		repo,
		editing,
		original: fromProject ? null : editing,
		fromProject,
		name: editing ?? "",
		title: guard?.title ?? "",
		command: guard === null ? "" : quoteCommand(guard.command),
		on: guard?.on ?? "push",
		required: guard?.required ?? true,
		enabled: guard?.enabled ?? true,
		step: String(guard?.step ?? 1),
		within: guard?.within === null || guard?.within === undefined ? "" : String(guard.within),
		memory:
			guard?.memory === null || guard?.memory === undefined ? "" : String(guard.memory / 1024 ** 3),
		paths: guard?.paths.join("\n") ?? "",
		env: Object.entries(guard?.env ?? {})
			.map(([key, value]) => `${key}=${value}`)
			.join("\n"),
		runIn: guard?.run_in ?? "host",
		image: guard?.image ?? "",
		containerfile: guard?.containerfile ?? "",
		services:
			guard === null || Object.keys(guard.services).length === 0
				? ""
				: JSON.stringify(guard.services, null, 2),
	};
}

/** Turn the form into a guard, or say what is wrong without guessing anything. */
function guardBody(draft: Draft): JsonObject {
	if (draft.name.trim() === "") {
		throw new Error("A guard needs a name");
	}
	let command: string[];
	try {
		command = parseCommand(draft.command);
	} catch (caught) {
		throw new Error(`Command: ${messageOf(caught)}`);
	}
	if (command.length === 0) {
		throw new Error("A guard needs a command");
	}
	const step = Number(draft.step);
	if (!Number.isInteger(step) || step <= 0) {
		throw new Error("Step must be a whole number above 0");
	}
	const env: Record<string, string> = {};
	for (const line of draft.env.split("\n")) {
		if (line.trim() === "") {
			continue;
		}
		const at = line.indexOf("=");
		const key = at > 0 ? line.slice(0, at).trim() : "";
		if (at <= 0 || key === "") {
			throw new Error(`Environment line needs KEY=VALUE: ${line.trim()}`);
		}
		env[key] = line.slice(at + 1);
	}
	const body: JsonObject = {
		command,
		title: draft.title,
		on: draft.on,
		required: draft.required,
		enabled: draft.enabled,
		step,
		paths: draft.paths
			.split("\n")
			.map((part) => part.trim())
			.filter((part) => part !== ""),
		env,
		run_in: draft.runIn,
	};
	if (draft.runIn === "container") {
		const image = draft.image.trim();
		const containerfile = draft.containerfile.trim();
		if ((image === "") === (containerfile === "")) {
			throw new Error("A guard that runs in a container needs an image or a containerfile");
		}
		if (image !== "") {
			body.image = image;
		} else {
			body.containerfile = containerfile;
		}
	}
	if (draft.runIn === "container" && draft.services.trim() !== "") {
		let parsed: unknown;
		try {
			parsed = JSON.parse(draft.services);
		} catch (caught) {
			throw new Error(`Services: ${messageOf(caught)}`);
		}
		if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
			throw new Error("Services must be a JSON object");
		}
		body.services = parsed as JsonObject;
	}
	if (draft.within.trim() !== "") {
		const within = Number(draft.within);
		if (!Number.isInteger(within) || within < 1 || within > 1440) {
			throw new Error("Limit must be a whole number of minutes from 1 to 1440");
		}
		body.within = within;
	}
	if (draft.memory.trim() !== "") {
		const gib = Number(draft.memory);
		if (!Number.isFinite(gib) || gib <= 0) {
			throw new Error("Memory must be a number above 0 GiB");
		}
		body.memory = Math.round(gib * 1024 ** 3);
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
		image: guard.image,
		containerfile: guard.containerfile,
		services: guard.services,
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

function GuardForm({
	draft,
	formError,
	onChange,
	onSave,
	onCancel,
}: {
	readonly draft: Draft;
	readonly formError: string | null;
	readonly onChange: (draft: Draft) => void;
	readonly onSave: () => void;
	readonly onCancel: () => void;
}) {
	return (
		<form
			className="flex flex-col gap-2 rounded-lg border border-base-content/20 p-3"
			onSubmit={(event) => {
				event.preventDefault();
				onSave();
			}}
		>
			{formError !== null && (
				<p className="text-error" role="alert">
					{formError}
				</p>
			)}
			<h2 className="font-semibold">
				{draft.editing === null ? "Add guard" : `Edit ${draft.editing}`}
			</h2>
			{draft.fromProject && (
				<p className="text-xs opacity-70">
					This makes the repo&apos;s own version of the project&apos;s guard.
				</p>
			)}
			<label className="flex flex-col gap-1">
				<span>Name</span>
				<input
					// biome-ignore lint/a11y/noAutofocus: the form opens in place of its row
					autoFocus
					className="input input-sm input-bordered"
					disabled={draft.original !== null || draft.fromProject}
					onChange={(event) => {
						onChange({ ...draft, name: event.target.value });
					}}
					value={draft.name}
				/>
			</label>
			<label className="flex flex-col gap-1">
				<span>Title</span>
				<input
					className="input input-sm input-bordered"
					onChange={(event) => {
						onChange({ ...draft, title: event.target.value });
					}}
					value={draft.title}
				/>
			</label>
			<label className="flex flex-col gap-1">
				<span>Command</span>
				<textarea
					className="textarea textarea-bordered textarea-sm"
					onChange={(event) => {
						onChange({ ...draft, command: event.target.value });
					}}
					value={draft.command}
				/>
			</label>
			<label className="flex items-center gap-2">
				<span>When it runs</span>
				<select
					aria-label="When it runs"
					onChange={(event) => {
						onChange({ ...draft, on: event.target.value === "request" ? "request" : "push" });
					}}
					value={draft.on}
				>
					<option value="push">Before each push</option>
					<option value="request">When asked for</option>
				</select>
			</label>
			<label className="flex items-center gap-2">
				<span>Where it runs</span>
				<select
					aria-label="Where it runs"
					onChange={(event) => {
						onChange({
							...draft,
							runIn: event.target.value === "container" ? "container" : "host",
						});
					}}
					value={draft.runIn}
				>
					<option value="host">On the host</option>
					<option value="container">In a container</option>
				</select>
			</label>
			{draft.runIn === "container" && (
				<>
					<label className="flex flex-col gap-1">
						<span>Image</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								onChange({ ...draft, image: event.target.value });
							}}
							value={draft.image}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Containerfile</span>
						<input
							className="input input-sm input-bordered"
							onChange={(event) => {
								onChange({ ...draft, containerfile: event.target.value });
							}}
							value={draft.containerfile}
						/>
					</label>
					<label className="flex flex-col gap-1">
						<span>Services (JSON: image, env, args, in_memory, port, ready, memory)</span>
						<textarea
							className="textarea textarea-bordered textarea-sm"
							onChange={(event) => {
								onChange({ ...draft, services: event.target.value });
							}}
							value={draft.services}
						/>
					</label>
				</>
			)}
			<label className="flex items-center gap-2">
				<input
					checked={draft.required}
					onChange={(event) => {
						onChange({ ...draft, required: event.target.checked });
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
						onChange({ ...draft, step: event.target.value });
					}}
					value={draft.step}
				/>
			</label>
			<label className="flex flex-col gap-1">
				<span>Limit (minutes)</span>
				<input
					className="input input-sm input-bordered"
					onChange={(event) => {
						onChange({ ...draft, within: event.target.value });
					}}
					value={draft.within}
				/>
			</label>
			<label className="flex flex-col gap-1">
				<span>Memory (GiB)</span>
				<input
					className="input input-sm input-bordered"
					onChange={(event) => {
						onChange({ ...draft, memory: event.target.value });
					}}
					value={draft.memory}
				/>
			</label>
			<label className="flex flex-col gap-1">
				<span>Paths (one a line)</span>
				<textarea
					className="textarea textarea-bordered textarea-sm"
					onChange={(event) => {
						onChange({ ...draft, paths: event.target.value });
					}}
					value={draft.paths}
				/>
			</label>
			<label className="flex flex-col gap-1">
				<span>Environment (KEY=VALUE, one a line)</span>
				<textarea
					className="textarea textarea-bordered textarea-sm"
					onChange={(event) => {
						onChange({ ...draft, env: event.target.value });
					}}
					value={draft.env}
				/>
			</label>
			<div className="flex gap-2">
				<button className="btn btn-sm btn-primary" type="submit">
					Save guard
				</button>
				<button className="btn btn-sm btn-ghost" onClick={onCancel} type="button">
					Cancel
				</button>
			</div>
		</form>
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
	draft,
	formError,
	onDraft,
	onSave,
	onCancel,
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
	readonly draft: Draft | null;
	readonly formError: string | null;
	readonly onDraft: (draft: Draft) => void;
	readonly onSave: () => void;
	readonly onCancel: () => void;
	readonly reload: () => Promise<void>;
}) {
	const effective = guard === "off" ? inherited : guard;
	const shown = effective ?? inherited;
	const title = shown?.title || name;
	const off = guard === "off" || effective?.enabled === false;
	const [busy, setBusy] = useState(false);
	const [imageCheck, setImageCheck] = useState<{
		readonly newer: boolean;
		readonly problem: string | null;
	} | null>(null);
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
	if (draft !== null) {
		return (
			<li className="rounded-lg border border-base-content/15 p-2">
				<GuardForm
					draft={draft}
					formError={formError}
					onCancel={onCancel}
					onChange={onDraft}
					onSave={onSave}
				/>
			</li>
		);
	}
	return (
		<li className="flex flex-col gap-1 rounded-lg border border-base-content/15 p-2">
			<div className="flex flex-wrap items-center gap-2">
				{mayChange && (
					<button
						aria-label={`Switch ${name} ${off ? "on" : "off"}`}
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
						{off ? "off" : "on"}
					</button>
				)}
				<span className="font-medium">{title}</span>
				<span className="text-xs opacity-70">
					{shown?.on === "request" ? "when asked for" : "before each push"}
				</span>
				{shown?.required === false && (
					<span className="badge badge-ghost badge-xs">not required</span>
				)}
				{inherited !== null && <span className="badge badge-ghost badge-xs">from project</span>}
				{shown?.within !== null && shown?.within !== undefined && (
					<span className="text-xs opacity-60">{`limit ${shown.within} min`}</span>
				)}
				<LastResult last={last} />
				{mayChange &&
					shown !== null &&
					shown !== undefined &&
					shown.run_in === "container" &&
					shown.image !== null && (
						<>
							<button
								className="btn btn-xs btn-ghost"
								disabled={busy}
								onClick={() => {
									void (async () => {
										setBusy(true);
										try {
											const answer = asObject(
												await ctx.call("orch_check_guard_image", {
													project,
													...(repo === null ? {} : { repo }),
													name,
												}),
											);
											const problem = asText(answer.problem);
											setImageCheck({
												newer: asFlag(answer.newer),
												problem: problem === "" ? null : problem,
											});
										} catch (error) {
											setImageCheck({ newer: false, problem: messageOf(error) });
										} finally {
											setBusy(false);
										}
									})();
								}}
								type="button"
							>
								Check for a newer image
							</button>
							{imageCheck !== null && (
								<span className="text-xs opacity-70">
									{imageCheck.problem !== null
										? imageCheck.problem
										: imageCheck.newer
											? "a newer one is out"
											: "up to date"}
								</span>
							)}
						</>
					)}
				{mayChange && shown !== null && shown !== undefined && (
					<>
						<button
							className="btn btn-xs btn-ghost"
							disabled={busy}
							onClick={() => {
								onDraft(draftOf(repo, name, shown, inherited !== null));
							}}
							type="button"
						>
							Edit
						</button>
						{inherited === null && (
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
						)}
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
				<code className="text-xs opacity-70">{quoteCommand(shown.command)}</code>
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
	const loadSeq = useRef(0);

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
		const seq = ++loadSeq.current;
		try {
			const info = await ctx.call("orch_get_project", { name: project });
			if (seq !== loadSeq.current) {
				return;
			}
			const repoList = asArray(asObject(info).repos).map((one) => ({
				name: asText(asObject(one).name),
				title: asText(asObject(one).title) || asText(asObject(one).name),
			}));
			const own = answerOf(await ctx.call("orch_list_guards", { project }));
			if (seq !== loadSeq.current) {
				return;
			}
			setProjectAnswer(own);
			const views: RepoView[] = [];
			for (const repo of repoList) {
				try {
					const answer = answerOf(
						await ctx.call("orch_list_guards", { project, repo: repo.name, defaults: true }),
					);
					if (seq !== loadSeq.current) {
						return;
					}
					views.push({ repo, answer, error: null });
				} catch (caught) {
					views.push({ repo, answer: null, error: messageOf(caught) });
				}
			}
			if (seq !== loadSeq.current) {
				return;
			}
			setRepoViews(views);
			setError(null);
		} catch (caught) {
			if (seq === loadSeq.current) {
				setError(messageOf(caught));
			}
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
		let body: JsonObject;
		try {
			body = guardBody(draft);
		} catch (caught) {
			setFormError(messageOf(caught));
			return;
		}
		const targetName = draft.name.trim();
		if (draft.editing === null) {
			const taken =
				draft.repo === null
					? projectAnswer?.guards[targetName] !== undefined
					: repoViews.some(
							(view) =>
								view.repo.name === draft.repo &&
								(view.answer?.guards[targetName] !== undefined ||
									projectAnswer?.guards[targetName] !== undefined),
						);
			if (taken) {
				setFormError(`A guard named ${targetName} is already there`);
				return;
			}
		}
		try {
			await ctx.call("orch_set_guard", {
				project,
				...(draft.repo === null ? {} : { repo: draft.repo }),
				name: targetName,
				guard: body,
			});
			setDraft(null);
			await load();
		} catch (caught) {
			setFormError(messageOf(caught));
		}
	};

	const formFor = (repo: string | null, editing: string | null) =>
		draft !== null && draft.repo === repo && draft.editing === editing ? draft : null;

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
	const projectAdd = formFor(null, null);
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
				{projectAdd !== null && (
					<GuardForm
						draft={projectAdd}
						formError={formError}
						onCancel={() => {
							setDraft(null);
							setFormError(null);
						}}
						onChange={(one) => {
							setDraft(one);
						}}
						onSave={() => {
							void save();
						}}
					/>
				)}
				<ul className="flex flex-col gap-2">
					{projectRows.map(([name, guard]) => (
						<GuardRow
							ctx={ctx}
							defaultGuard={null}
							draft={formFor(null, name)}
							formError={formError}
							guard={guard}
							inherited={null}
							key={name}
							last={projectAnswer.last[name]}
							mayChange={mayChange}
							name={name}
							onCancel={() => {
								setDraft(null);
								setFormError(null);
							}}
							onDraft={(one) => {
								setFormError(null);
								setDraft(one);
							}}
							onSave={() => {
								void save();
							}}
							project={project}
							reload={load}
							repo={null}
						/>
					))}
				</ul>
			</section>
			{repoViews.map(({ repo, answer, error: repoError }) => {
				if (answer === null) {
					return (
						<section aria-label={repo.name} className="flex flex-col gap-2" key={repo.name}>
							<h2 className="text-lg font-semibold">{repo.title}</h2>
							<p className="text-error" role="alert">
								{repoError}
							</p>
						</section>
					);
				}
				const names = [
					...new Set([...Object.keys(projectAnswer.guards), ...Object.keys(answer.guards)]),
				];
				const defaultNames = Object.keys(answer.defaults);
				const missingDefaults = defaultNames.filter(
					(name) => answer.guards[name] === undefined && projectAnswer.guards[name] === undefined,
				);
				const repoAdd = formFor(repo.name, null);
				return (
					<section aria-label={repo.name} className="flex flex-col gap-2" key={repo.name}>
						<h2 className="text-lg font-semibold">{repo.title}</h2>
						{answer.defaultsProblem !== null && (
							<p className="text-xs opacity-70">{answer.defaultsProblem}</p>
						)}
						{mayChange && missingDefaults.length > 0 && (
							<div className="flex flex-wrap items-center gap-2 rounded-lg border border-dashed border-base-content/20 p-2">
								<span>udl suggests these for this repo</span>
								{missingDefaults.map((name) => {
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
											let failed: string | null = null;
											for (const name of missingDefaults) {
												const one = answer.defaults[name];
												if (one === undefined) {
													continue;
												}
												try {
													await ctx.call("orch_set_guard", {
														project,
														repo: repo.name,
														name,
														guard: guardJson(one),
													});
												} catch (caught) {
													failed = messageOf(caught);
													break;
												}
											}
											await load();
											if (failed !== null) {
												ctx.toast(failed, "error");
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
						{repoAdd !== null && (
							<GuardForm
								draft={repoAdd}
								formError={formError}
								onCancel={() => {
									setDraft(null);
									setFormError(null);
								}}
								onChange={(one) => {
									setDraft(one);
								}}
								onSave={() => {
									void save();
								}}
							/>
						)}
						<ul className="flex flex-col gap-2">
							{names.map((name) => {
								const own = answer.guards[name];
								const projectGuard = projectAnswer.guards[name];
								const inheritedProject =
									projectGuard !== undefined && projectGuard !== "off" ? projectGuard : null;
								const inherited = own === undefined || own === "off" ? inheritedProject : null;
								const guard: GuardView | "off" = own === undefined ? (inherited ?? "off") : own;
								return (
									<GuardRow
										ctx={ctx}
										defaultGuard={answer.defaults[name] ?? null}
										draft={formFor(repo.name, name)}
										formError={formError}
										guard={guard}
										inherited={inherited}
										key={name}
										last={answer.last[name] ?? projectAnswer.last[name]}
										mayChange={mayChange && answer.mayChange}
										name={name}
										onCancel={() => {
											setDraft(null);
											setFormError(null);
										}}
										onDraft={(one) => {
											setFormError(null);
											setDraft(one);
										}}
										onSave={() => {
											void save();
										}}
										project={project}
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
