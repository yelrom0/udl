import type { UIContext } from "@udl/ui-sdk";
import { useId, useState } from "react";
import { useRunners } from "../hooks";
import { messageOf } from "../json";
import type { AgentDetail, Powers } from "../model";
import { FallbackList } from "./fallbacks";

/** What the editor is given: the agent it changes (null: a new one), and what to do when it is
 * saved or put away. The harnesses it offers are its own read (`orch_list_runners`). */
export interface AgentEditorProps {
	readonly ctx: UIContext;
	readonly agent: AgentDetail | null;
	/** The agents a new one may be made like (62.14). */
	readonly agents?: readonly AgentDetail[];
	/** Whether the caller may set the bound fields (62.14); defaults to true. */
	readonly canAdmin?: boolean;
	readonly onDone: () => void | Promise<void>;
	readonly onCancel: () => void;
}

/** What a new agent is: an implementer on the local host, with every power off. */
const NEW: AgentDetail = {
	name: "",
	title: "",
	runner: "",
	model: "",
	fallbacks: [],
	sign_ins: [],
	host: "local",
	role: "implementer",
	manager: null,
	manages: { assign: false, answer: false, review: false, plan: false, agents: false },
	projects: [],
	brief: "",
	max_nudges: 3,
	max_open_tasks: 3,
	enabled: true,
	paused: false,
	made_by: "",
};

/** The four powers a manager may be given, in the order the plan names them (O-D10). */
const POWERS: readonly { name: keyof Powers; label: string; said: string }[] = [
	{ name: "assign", label: "Assign", said: "Queue suggested tasks to its reports" },
	{ name: "answer", label: "Answer", said: "Answer its reports' questions" },
	{ name: "review", label: "Review", said: "Its OK is needed before a report's task is ready" },
	{ name: "plan", label: "Plan", said: "Create and split tasks within its reports' features" },
	{ name: "agents", label: "Agents", said: "Make agents within the rights it holds itself" },
];

/** The roles a person may give an agent (27.9). */
const ROLES: readonly string[] = ["implementer", "manager", "reviewer"];

/** Each of a list, once, in the order it appears. */
function once(values: readonly string[]): string[] {
	return [...new Set(values)];
}

/**
 * An agent's editor (29.6): what it runs, where, which model, its role and its brief — and, for
 * a manager, the four powers its reports may be given. Who it reports to is the tree's drag,
 * not a field: a form would let it name a loop.
 */
export function AgentEditor({
	ctx,
	agent,
	agents = [],
	canAdmin = true,
	onDone,
	onCancel,
}: AgentEditorProps) {
	const id = useId();
	const { items: runners, problems, answered, loaded } = useRunners(ctx);
	const editing = agent !== null;
	const [like, setLike] = useState("");
	const [name, setName] = useState(agent?.name ?? NEW.name);
	const [title, setTitle] = useState(agent?.title ?? NEW.title);
	const [runner, setRunner] = useState(agent?.runner ?? NEW.runner);
	const [host, setHost] = useState(agent?.host ?? NEW.host);
	const [model, setModel] = useState(agent?.model ?? NEW.model);
	const [fallbacks, setFallbacks] = useState<readonly string[]>(agent?.fallbacks ?? NEW.fallbacks);
	const [signIns, setSignIns] = useState<readonly string[]>(agent?.sign_ins ?? NEW.sign_ins);
	const [role, setRole] = useState(agent?.role ?? NEW.role);
	const [brief, setBrief] = useState(agent?.brief ?? NEW.brief);
	const [maxOpen, setMaxOpen] = useState(
		agent?.max_open_tasks && agent.max_open_tasks >= 1 ? agent.max_open_tasks : NEW.max_open_tasks,
	);
	const [powers, setPowers] = useState<Powers>(agent?.manages ?? NEW.manages);
	const [saving, setSaving] = useState(false);
	// (The agent's own host is offered even when no host answered: a page does not rename where
	// an agent runs because the host it is on is not up.)
	const hosts = once([...runners.map((one) => one.host), ...(agent === null ? [] : [agent.host])]);
	const names = once(runners.map((one) => one.runner));
	const models = runners
		.filter((one) => one.runner === runner && one.host === host)
		.flatMap((one) => one.models);
	const offeredSignIns = once(
		runners
			.filter((one) => one.runner === runner && one.host === host)
			.flatMap((one) => one.sign_ins)
			.map((one) => one.name)
			.filter((name) => name !== "Default"),
	);
	const save = async (): Promise<void> => {
		setSaving(true);
		try {
			const originalSignIns = agent?.sign_ins ?? NEW.sign_ins;
			const signInsChanged =
				signIns.length !== originalSignIns.length ||
				signIns.some((one, at) => one !== originalSignIns[at]);
			await ctx.call("orch_set_agent", {
				name,
				...(like === "" ? {} : { like }),
				title,
				runner,
				host,
				model,
				fallbacks: fallbacks.filter((one) => one !== model),
				...(signInsChanged ? { sign_ins: [...signIns] } : {}),
				role,
				brief,
				max_open_tasks: maxOpen,
				manages: {
					assign: powers.assign,
					answer: powers.answer,
					review: powers.review,
					plan: powers.plan,
					agents: powers.agents,
				},
			});
			await onDone();
		} catch (failure) {
			ctx.toast(messageOf(failure), "error");
		} finally {
			setSaving(false);
		}
	};
	return (
		<form
			aria-label={editing ? `Edit ${agent.name}` : "New agent"}
			className="flex flex-col gap-3 rounded-xl border border-base-content/20 p-3"
			onSubmit={(event) => {
				event.preventDefault();
				void save();
			}}
		>
			{!editing && (
				<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-like`}>
					Like
					<select
						aria-label="Like"
						className="select select-bordered select-sm"
						id={`${id}-like`}
						onChange={(event) => {
							const picked = event.target.value;
							setLike(picked);
							const one = agents.find((found) => found.name === picked);
							if (one !== undefined) {
								setRunner(one.runner);
								setHost(one.host);
								setModel(one.model);
								setFallbacks(one.fallbacks);
								setRole(one.role);
							}
						}}
						value={like}
					>
						<option value="">Nobody</option>
						{agents.map((one) => (
							<option key={one.name} value={one.name}>
								{one.name}
							</option>
						))}
					</select>
				</label>
			)}
			{!canAdmin && (
				<p className="text-xs opacity-70" id={`${id}-locked`}>
					Machine, harness and model come from the agent it is like. Changing them needs a workspace
					admin.
				</p>
			)}
			<div className="grid gap-3 sm:grid-cols-2">
				<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-name`}>
					Name
					<input
						aria-label="Name"
						className="input input-bordered input-sm font-mono"
						disabled={editing}
						id={`${id}-name`}
						onChange={(event) => {
							setName(event.target.value);
						}}
						value={name}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-title`}>
					Title
					<input
						aria-label="Title"
						className="input input-bordered input-sm"
						id={`${id}-title`}
						onChange={(event) => {
							setTitle(event.target.value);
						}}
						value={title}
					/>
				</label>
				<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-runner`}>
					Runner
					{!loaded ? (
						// (The read is the editor's own, and it lands after the form opens: a field
						// that becomes a select under a person's typing would lose what they typed.
						// Until it answers, the field is disabled and says so.)
						<input
							aria-describedby={!canAdmin ? `${id}-locked` : undefined}
							aria-label="Runner"
							className="input input-bordered input-sm"
							disabled
							id={`${id}-runner`}
							placeholder="Reading the harnesses…"
							// (Disabled, so it takes nothing: an agent being edited still says what it
							// runs on while the harnesses are read.)
							value={runner}
						/>
					) : names.length === 0 ? (
						// (No host answered what it has installed — a headless one, or a host that is
						// not up yet. A select with nothing in it would be a dead end: a person may
						// still name the runner their agent runs on.)
						<input
							aria-describedby={!canAdmin ? `${id}-locked` : undefined}
							aria-label="Runner"
							className="input input-bordered input-sm"
							disabled={!canAdmin}
							id={`${id}-runner`}
							onChange={(event) => {
								setRunner(event.target.value);
								setModel("");
								setFallbacks([]);
							}}
							placeholder="claude-code"
							value={runner}
						/>
					) : (
						<select
							aria-describedby={!canAdmin ? `${id}-locked` : undefined}
							aria-label="Runner"
							className="select select-bordered select-sm"
							disabled={!canAdmin}
							id={`${id}-runner`}
							onChange={(event) => {
								setRunner(event.target.value);
								setModel("");
								setFallbacks([]);
							}}
							value={runner}
						>
							<option value="">Choose one…</option>
							{names.map((one) => (
								<option key={one} value={one}>
									{one}
								</option>
							))}
						</select>
					)}
				</label>
				<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-host`}>
					Host
					<select
						aria-describedby={!canAdmin ? `${id}-locked` : undefined}
						aria-label="Host"
						className="select select-bordered select-sm"
						disabled={!canAdmin}
						id={`${id}-host`}
						onChange={(event) => {
							setHost(event.target.value);
						}}
						value={host}
					>
						{once([...hosts, "local"]).map((one) => (
							<option key={one} value={one}>
								{one}
							</option>
						))}
					</select>
				</label>
				<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-model`}>
					Model
					<select
						aria-describedby={!canAdmin ? `${id}-locked` : undefined}
						aria-label="Model"
						className="select select-bordered select-sm"
						disabled={!canAdmin}
						id={`${id}-model`}
						onChange={(event) => {
							const next = event.target.value;
							setModel(next);
							setFallbacks((current) => current.filter((one) => one !== next));
						}}
						value={model}
					>
						<option value="">Its runner's default</option>
						{models.map((one) => (
							<option key={one.id} value={one.id}>
								{one.name}
							</option>
						))}
						{/* (A model its host did not list — one it runs today, or a host that is down — is
						still the truth about the agent: the select shows it rather than the default.) */}
						{model !== "" && !models.some((one) => one.id === model) && (
							<option value={model}>{model}</option>
						)}
					</select>
				</label>
				<FallbackList
					describedBy={!canAdmin ? `${id}-locked` : undefined}
					disabled={!canAdmin}
					models={models}
					onChange={setFallbacks}
					primary={model}
					value={fallbacks}
				/>
				<fieldset className="flex flex-col gap-1 text-xs">
					<legend>Sign-ins in order (empty: Default)</legend>
					<div className="flex flex-wrap gap-1">
						{offeredSignIns
							.filter((name) => !signIns.includes(name))
							.map((name) => (
								<button
									key={name}
									type="button"
									className="btn btn-xs"
									onClick={() => setSignIns([...signIns, name])}
								>
									Add {name}
								</button>
							))}
					</div>
					<ol aria-label="Agent sign-ins" className="flex flex-col gap-1">
						{signIns.map((name, at) => (
							<li key={name} className="flex items-center gap-1">
								<span className="font-mono">{name}</span>
								<button
									type="button"
									className="btn btn-ghost btn-xs"
									disabled={!canAdmin || at === 0}
									onClick={() => {
										const next = [...signIns];
										const before = next[at - 1];
										const current = next[at];
										if (before !== undefined && current !== undefined) {
											next[at - 1] = current;
											next[at] = before;
											setSignIns(next);
										}
									}}
								>
									Up {name}
								</button>
								<button
									type="button"
									className="btn btn-ghost btn-xs"
									disabled={!canAdmin}
									onClick={() => setSignIns(signIns.filter((one) => one !== name))}
								>
									Remove {name}
								</button>
							</li>
						))}
					</ol>
				</fieldset>
				<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-role`}>
					Role
					<select
						aria-label="Role"
						className="select select-bordered select-sm"
						id={`${id}-role`}
						onChange={(event) => {
							setRole(event.target.value);
						}}
						value={role}
					>
						{ROLES.map((one) => (
							<option key={one} value={one}>
								{one}
							</option>
						))}
					</select>
				</label>
			</div>
			<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-open`}>
				Open tasks at once
				<input
					aria-label="Open tasks at once"
					className="input input-bordered input-sm w-24"
					id={`${id}-open`}
					max={10}
					min={1}
					onChange={(event) => {
						setMaxOpen(Number(event.target.value));
					}}
					type="number"
					value={maxOpen}
				/>
			</label>
			<label className="flex flex-col gap-1 text-xs" htmlFor={`${id}-brief`}>
				Brief
				<textarea
					aria-label="Brief"
					className="textarea textarea-bordered textarea-sm min-h-24"
					id={`${id}-brief`}
					onChange={(event) => {
						setBrief(event.target.value);
					}}
					value={brief}
				/>
			</label>
			{role === "manager" && (
				<fieldset className="flex flex-col gap-1">
					<legend className="text-xs opacity-70">What it may do for its reports</legend>
					{POWERS.map((one) => (
						<label className="flex items-center gap-2 text-sm" key={one.name}>
							<input
								checked={powers[one.name]}
								className="checkbox checkbox-sm"
								onChange={(event) => {
									setPowers({ ...powers, [one.name]: event.target.checked });
								}}
								type="checkbox"
							/>
							<span>{one.label}</span>
							<span className="text-xs opacity-60">{one.said}</span>
						</label>
					))}
				</fieldset>
			)}
			{answered && problems.length > 0 && (
				<p className="text-xs opacity-60">{`Some hosts could not be asked: ${problems.join("; ")}`}</p>
			)}
			<div className="flex gap-2">
				<button
					className="btn btn-sm btn-primary"
					// (A new agent saved before the harnesses answer would have no runner at all.)
					disabled={saving || !loaded}
					type="submit"
				>
					Save
				</button>
				<button className="btn btn-sm btn-ghost" onClick={onCancel} type="button">
					Cancel
				</button>
			</div>
		</form>
	);
}
