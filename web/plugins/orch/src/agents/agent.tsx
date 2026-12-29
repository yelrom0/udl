import type { RouteProps } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useState } from "react";
import type { Entry } from "../contents";
import { agentCrumbs } from "../crumbs";
import { counted } from "../format";
import { useAgent, useReading, useSession } from "../hooks";
import { asObject, asText, messageOf } from "../json";
import { Markdown } from "../markdown";
import { type AgentUsage, switchedNote } from "../model";
import { ModelLink } from "../modelLink";
import { Page, Said } from "../page";
import { Contents, entryOf, Section } from "../sections";
import { useSelectedProject } from "../stores/project";
import { workspaceHref } from "../workspace";
import { AgentEditor } from "./editor";
import { MadeBy } from "./madeBy";
import { OpenTasks } from "./openTasks";
import { Queue } from "./queue";
import { Transcript } from "./transcript";
import { whereOf } from "./tree";
import { usageLineOf, usageToneOf, usageWordsOf } from "./usage";

/**
 * What an agent's page is made of, in its order (29.14's contents list): its usage only when
 * there is a usage to say, since that section is drawn only then.
 */
function entriesOf(usage: boolean): readonly Entry[] {
	return [
		entryOf("queue", "Queue"),
		entryOf("open", "Open tasks"),
		entryOf("session", "Session"),
		...(usage ? [entryOf("usage", "Usage left")] : []),
		entryOf("brief", "Brief"),
		entryOf("powers", "Powers"),
	];
}

/** Whether the page says what the agent has left (29.6): its line, its money or its allowance. */
function saysUsage(usage: AgentUsage | null): usage is AgentUsage {
	return (
		usage !== null &&
		(usageLineOf(usage) !== "" ||
			(usage.problem !== null && usage.problem !== "") ||
			usage.paid !== null ||
			usage.free !== null ||
			usage.requests_today > 0)
	);
}

/** What a status looks like: its word and the dot's colour (DESIGN.md's own table). */
const DOTS: Readonly<Record<string, string>> = {
	working: "bg-success",
	waiting: "bg-info",
	limited: "bg-warning",
	offline: "bg-error",
	paused: "bg-neutral",
	idle: "bg-base-300",
};

/**
 * An agent (29.6): its status and what it runs on, its queue in udl's order (each task's size,
 * the current one's open pull), what that queue comes to in points and hours, its session —
 * what it has used, what it last said, and its transcript as its runner streams — and what a
 * person may do to it: pause or resume it, stop its session, give it a token, or edit it.
 */
export const AgentPage: Component<RouteProps> = ({ ctx, params, search }) => {
	const name = params.name ?? "";
	const { info, usage, agents, tasks, merge, progress, loaded, error, refresh } = useAgent(
		ctx,
		name,
	);
	const agent = info?.agent ?? null;
	const project = useSelectedProject();
	const currentModel = info?.current_model || agent?.model || "";
	// (A page opened from a task names the session it came from: a task's session is the one
	// that ran it, which may not be the agent's current one.)
	const current = info?.session ?? null;
	const chosen = search.session ?? current?.id ?? "";
	const { session: transcript } = useSession(ctx, chosen);
	const [editing, setEditing] = useState(false);
	const [token, setToken] = useState<string | null>(null);
	const [saying, setSaying] = useState("");
	const [busy, setBusy] = useState(false);
	const reading = useReading(!loaded && error === null);
	// (The card follows the session the page is showing: the current one, or one a task's page
	// sent it to. Its own answer is the current one's until the session's read comes back.)
	const session = transcript ?? current;
	const rate = progress.models.find((one) => one.model === agent?.model)?.hours_per_point ?? null;
	const write = async (operation: string, request: Record<string, string>): Promise<void> => {
		setBusy(true);
		try {
			await ctx.call(operation, request);
			await refresh();
		} catch (failure) {
			ctx.toast(messageOf(failure), "error");
		} finally {
			setBusy(false);
		}
	};
	const page = `agent/${name}`;
	return (
		<Page
			crumbs={agentCrumbs(agent?.name ?? name)}
			ctx={ctx}
			title={
				agent === null
					? name === ""
						? "Agent"
						: name
					: agent.title === ""
						? agent.name
						: agent.title
			}
		>
			{error !== null && <p className="text-error">{error}</p>}
			{reading && <Said>Reading the agent…</Said>}
			{agent !== null && <Contents entries={entriesOf(saysUsage(usage))} page={page} />}
			{agent !== null && info !== null && (
				<>
					<div className="flex flex-wrap items-baseline gap-2">
						<span className="font-mono text-sm">{agent.name}</span>
						<span
							aria-label={info.status === "" ? "idle" : info.status}
							className={`inline-block size-2 rounded-full ${DOTS[info.status] ?? DOTS.idle}`}
							role="img"
						/>
						<span className="text-xs">{info.status === "" ? "idle" : info.status}</span>
						<span className="badge badge-ghost badge-sm border-base-content/20">{agent.role}</span>
						<span className="text-xs opacity-70">
							{agent.runner !== "" && (
								<>
									{agent.runner}
									{" · "}
								</>
							)}
							{currentModel !== "" && (
								<>
									<ModelLink model={currentModel} />
									{agent.host !== "" && " · "}
								</>
							)}
							{agent.host}
						</span>
						{info.current_model !== agent.model && (
							<span className="text-xs opacity-70">
								{switchedNote(info.current_model, agent.model, info.outages)}
							</span>
						)}
						{agent.fallbacks.length > 0 && (
							<span className="text-xs opacity-70">{`Fallbacks: ${agent.fallbacks.join(", ")}`}</span>
						)}
						<span className="text-xs opacity-70">{`Sign-in: ${info.sign_in}`}</span>
						{info.sign_ins.length > 0 && (
							<span className="text-xs opacity-70">{`Sign-ins: ${info.sign_ins.join(", ")}`}</span>
						)}
						<span className="text-xs opacity-60">{`reports to ${whereOf(agents, agent.name)}`}</span>
						{agent.made_by !== "" && <MadeBy value={agent.made_by} />}
					</div>
					<div className="flex flex-wrap gap-2">
						{info.can_control && (
							<button
								className="btn btn-xs btn-ghost"
								disabled={busy}
								onClick={() => {
									void write(agent.paused ? "orch_resume_agent" : "orch_pause_agent", {
										name: agent.name,
									});
								}}
								type="button"
							>
								{agent.paused ? "Resume" : "Pause"}
							</button>
						)}
						{session !== null && (
							<button
								className="btn btn-xs btn-ghost"
								disabled={busy}
								onClick={() => {
									void write("orch_stop_session", { session: session.id });
								}}
								type="button"
							>
								Stop its session
							</button>
						)}
						{info.can_control && (
							<>
								<button
									className="btn btn-xs btn-ghost"
									disabled={busy}
									onClick={() => {
										setBusy(true);
										void ctx
											.call("orch_issue_token", { agent: agent.name })
											.then((answer) => {
												setToken(asText(asObject(answer).token));
											})
											.catch((failure: unknown) => {
												ctx.toast(messageOf(failure), "error");
											})
											.finally(() => {
												setBusy(false);
											});
									}}
									type="button"
								>
									Issue a token
								</button>
								<button
									className="btn btn-xs btn-ghost"
									onClick={() => {
										setEditing(true);
									}}
									type="button"
								>
									Edit
								</button>
								<button
									className="btn btn-xs btn-ghost text-error"
									disabled={busy}
									onClick={() => {
										void (async () => {
											if (!(await ctx.confirm(`Delete ${agent.name}?`, { ok: "Delete" }))) {
												return;
											}
											setBusy(true);
											try {
												await ctx.call("orch_delete_agent", { name: agent.name });
												ctx.navigate(workspaceHref("/ui/p/orch/agents"));
											} catch (failure) {
												ctx.toast(messageOf(failure), "error");
											} finally {
												setBusy(false);
											}
										})();
									}}
									type="button"
								>
									Delete
								</button>
							</>
						)}
					</div>
					{token !== null && (
						<div className="rounded-lg border border-warning/40 bg-warning/10 p-2 text-xs">
							<p>Copy it now: it is shown once.</p>
							<p className="opacity-70">New token</p>
							<code className="font-mono break-all">{token}</code>
						</div>
					)}
					{info.outages.length > 0 && (
						<div className="flex flex-col gap-1 rounded-lg border border-warning/40 bg-warning/10 p-2 text-xs">
							<p className="font-medium">Models out</p>
							{info.outages.map((outage) => (
								<div
									className="flex flex-wrap items-center gap-2"
									key={`${outage.model}-${outage.since}`}
								>
									<span className="font-mono">{outage.model}</span>
									<span>{`back ${new Date(outage.until).toLocaleString()}`}</span>
									{outage.why !== "" && <span className="opacity-70">{outage.why}</span>}
									<button
										className="btn btn-xs btn-ghost"
										disabled={busy}
										onClick={() => {
											void write("orch_clear_outage", {
												name: agent.name,
												model: outage.model,
											});
										}}
										type="button"
									>
										{outage.model === agent.model
											? "Try the first choice again"
											: `Try ${outage.model} again`}
									</button>
								</div>
							))}
							<p className="opacity-70">
								A session already on a fallback stays on it until its task ends.
							</p>
						</div>
					)}
					{editing && (
						<AgentEditor
							agent={agent}
							ctx={ctx}
							onCancel={() => {
								setEditing(false);
							}}
							onDone={async () => {
								try {
									await refresh();
								} catch {
									// (A read that fails is said on the page; the editor closes all the same.)
								} finally {
									setEditing(false);
								}
							}}
						/>
					)}
					<div className="grid gap-4 lg:grid-cols-3">
						<div className="flex flex-col gap-4 lg:col-span-2">
							<Section id="open" label="Open tasks" page={page} title="Open tasks">
								{info.open.length === 0 ? (
									<p className="text-sm opacity-60">No open task.</p>
								) : (
									<OpenTasks label="Open tasks" tasks={info.open} />
								)}
							</Section>
							<Section id="queue" label="Its queue" page={page} title="Queue">
								<Queue
									agent={agent.name}
									ctx={ctx}
									entries={info.queue}
									hoursPerPoint={rate}
									merge={merge}
									refresh={refresh}
									tasks={tasks}
								/>
							</Section>
							<Section id="session" label="Session" page={page} title="Session">
								{session === null ? (
									<p className="text-sm opacity-60">It is not in a session.</p>
								) : (
									<>
										{session.id !== current?.id && (
											<p className="text-xs opacity-60">
												Showing the session it ran that task in, not its current one.
											</p>
										)}
										<p className="flex flex-wrap gap-2 text-xs opacity-70">
											<span className="badge badge-ghost badge-sm border-base-content/20">
												{session.state}
											</span>
											<span>{`turn ${session.turns}`}</span>
											<span>{`${counted(session.tokens_in)} in · ${counted(session.tokens_out)} out`}</span>
											{session.cost !== null && <span>{`$${session.cost.toFixed(2)}`}</span>}
											{session.task !== "" && <span>{`on ${session.task}`}</span>}
										</p>
										{transcript === null ? null : (
											<p className="text-xs opacity-70">{`Sign-in: ${transcript.sign_in}`}</p>
										)}
										<Transcript ctx={ctx} project={project} said={transcript?.events ?? []} />
										{session.id === current?.id && (
											<form
												className="flex flex-col gap-2"
												onSubmit={(event) => {
													event.preventDefault();
													const text = saying.trim();
													if (text === "") {
														return;
													}
													setBusy(true);
													void ctx
														.call("orch_send", { agent: agent.name, text })
														.then(() => {
															setSaying("");
															return refresh();
														})
														.catch((failure: unknown) => {
															ctx.toast(messageOf(failure), "error");
														})
														.finally(() => {
															setBusy(false);
														});
												}}
											>
												<label className="flex flex-col gap-1 text-xs" htmlFor="say-something">
													Say something to it
													<textarea
														className="textarea textarea-bordered textarea-sm min-h-20"
														id="say-something"
														onChange={(event) => {
															setSaying(event.target.value);
														}}
														value={saying}
													/>
												</label>
												<div>
													<button className="btn btn-sm btn-primary" disabled={busy} type="submit">
														Send
													</button>
												</div>
											</form>
										)}
									</>
								)}
							</Section>
						</div>
						<div className="flex flex-col gap-4">
							{saysUsage(usage) && (
								<Section id="usage" label="Its usage" page={page} title="Usage left">
									{usageLineOf(usage) === "" ? null : (
										<p className={`text-sm font-medium ${usageToneOf(usage)}`}>
											{usageLineOf(usage)}
										</p>
									)}
									{usage.sign_in !== undefined && usage.sign_in !== "Default" && (
										<p className="text-xs opacity-70">{`Sign-in: ${usage.sign_in}`}</p>
									)}
									{usageWordsOf(usage).map((words) => (
										<p className="text-xs opacity-70" key={words}>
											{words}
										</p>
									))}
								</Section>
							)}
							<Section id="brief" label="Its brief" page={page} title="Brief">
								{agent.brief === "" ? (
									<p className="text-sm opacity-70">It has no brief.</p>
								) : (
									<Markdown compact text={agent.brief} />
								)}
							</Section>
							<Section id="powers" label="Its powers" page={page} title="Powers">
								{agent.role === "manager" ? (
									<ul className="flex flex-col gap-1 text-sm">
										{(
											[
												["assign", "Assign"],
												["answer", "Answer"],
												["review", "Review"],
												["plan", "Plan"],
											] as const
										).map(([power, label]) => (
											<li key={power}>{`${agent.manages[power] ? "✓" : "—"} ${label}`}</li>
										))}
									</ul>
								) : (
									<p className="text-sm opacity-60">It is not a manager: it has no powers.</p>
								)}
							</Section>
						</div>
					</div>
				</>
			)}
		</Page>
	);
};
