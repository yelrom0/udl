import type { UIContext } from "@udl/ui-sdk";
import { anyJson, list, made, type Read, record, shape, text } from "@udl/ui-sdk/read";
import { useCallback, useEffect, useState } from "react";
import { messageOf } from "../json";
import { coalesced, onChanges, orNone } from "../stores/once";

/** One gate job as the task's Tests section draws it (63.5). */
const Gate = shape({
	id: text,
	purpose: text,
	check: text,
	state: text,
	host: text,
	queued_at: text,
	started_at: text,
	ended_at: text,
	why: text,
	output: text,
	pull: text,
});
export type GateRow = Read<typeof Gate>;

/** One found test as the task's Tests section draws it (63.5, 63.8). */
const FoundTest = shape({ id: text, name: text, command: text, host: text, agent: text });
export type FoundTestRow = Read<typeof FoundTest>;

/** A repo's checks: its gate and the named checks beside it. */
const Checks = made(shape({ name: text, checks: record(anyJson) }), ({ name, checks }) => ({
	name,
	checks: ["gate", ...Object.keys(checks)],
}));
export type RepoChecks = Read<typeof Checks>;

/** What `orch_gates`, `orch_list_tests` and `orch_get_project` answer. */
const Gates = shape({ items: list(Gate) });
const FoundTests = shape({ items: list(FoundTest) });
const ProjectChecks = shape({ repos: list(Checks) });

/** The words a job's state is shown in (63.5): a person reads them, not the enum. */
export function stateWords(state: string): string {
	switch (state) {
		case "waiting":
			return "Waiting its turn";
		case "running":
			return "Running";
		case "passed":
			return "Passed";
		case "failed":
			return "Failed";
		case "stopped":
			return "Stopped";
		case "void":
			return "Voided";
		default:
			return state;
	}
}

const ENDED = new Set(["passed", "failed", "stopped", "void"]);

/** A timestamp in the reader's own time zone (63.5). */
export function localTime(value: string): string {
	if (value === "") {
		return "";
	}
	const at = new Date(value);
	if (Number.isNaN(at.getTime())) {
		return value;
	}
	return new Intl.DateTimeFormat(undefined, {
		year: "numeric",
		month: "short",
		day: "numeric",
		hour: "2-digit",
		minute: "2-digit",
		timeZoneName: "short",
	}).format(at);
}

/** The "Tests here" section of a task's page (63.5): its gate jobs newest first, each with the
 * end of its output and a stop button while it waits or runs; a button per repo check; and the
 * tests found in its worktree, each with a stop button. */
export function TestsHere({
	ctx,
	task,
	project,
	repo,
}: {
	readonly ctx: UIContext;
	readonly task: string;
	readonly project: string;
	readonly repo: string;
}) {
	const [gates, setGates] = useState<readonly GateRow[]>([]);
	const [outputs, setOutputs] = useState<Readonly<Record<string, string>>>({});
	const [tests, setTests] = useState<readonly FoundTestRow[]>([]);
	const [repos, setRepos] = useState<readonly RepoChecks[]>([]);
	const [busy, setBusy] = useState(false);
	const read = useCallback(async () => {
		const [listed, found, info] = await Promise.all([
			orNone(ctx.call("orch_gates", { project, task, limit: 50 })),
			orNone(ctx.call("orch_list_tests", { project, task, limit: 50 })),
			orNone(ctx.call("orch_get_project", { name: project })),
		]);
		const rows = [...Gates.parse(listed).items].sort((a, b) =>
			b.queued_at.localeCompare(a.queued_at),
		);
		setGates(rows);
		// (Only the newest ended job's output is read by itself; the others when opened.)
		const newestEnded = rows.find((row) => ENDED.has(row.state));
		if (newestEnded !== undefined && newestEnded.output === "") {
			const one = await orNone(ctx.call("orch_get_gate", { job: newestEnded.id }));
			if (one !== undefined) {
				const full = Gate.parse(one);
				setOutputs((previous) => ({ ...previous, [newestEnded.id]: full.output }));
			}
		}
		setTests(FoundTests.parse(found).items);
		const all = ProjectChecks.parse(info).repos;
		const only = repo !== "" ? all.filter((one) => one.name === repo) : all.length === 1 ? all : [];
		setRepos(only);
	}, [ctx, task, project, repo]);
	useEffect(() => {
		let stopped = false;
		const reads = coalesced(
			async () => {
				if (!stopped) {
					await read();
				}
			},
			undefined,
			true,
		);
		const unsubscribe = onChanges(
			ctx,
			["orch_gate_job", "orch_task", "orch_link", "orch_project", "orch_feature"],
			() => project,
			() => {
				void reads.ask();
			},
		);
		void reads.ask();
		return () => {
			stopped = true;
			reads.stop();
			unsubscribe();
		};
	}, [ctx, read, project]);
	const open = async (id: string): Promise<void> => {
		try {
			const one = await ctx.call("orch_get_gate", { job: id });
			setOutputs((previous) => ({ ...previous, [id]: Gate.parse(one).output }));
		} catch (failure) {
			ctx.toast(messageOf(failure), "error");
		}
	};
	const act = async (name: string, request: Record<string, string>): Promise<void> => {
		setBusy(true);
		try {
			await ctx.call(name, request);
			await read();
		} catch (failure) {
			ctx.toast(messageOf(failure), "error");
		} finally {
			setBusy(false);
		}
	};
	return (
		<div className="flex flex-col gap-3">
			<div className="flex flex-wrap gap-2">
				{repos.flatMap((repo) =>
					repo.checks.map((check) => (
						<button
							className="btn btn-xs btn-ghost"
							disabled={busy}
							key={`${repo.name}:${check}`}
							onClick={() => {
								void act("orch_run_checks", { key: task, project, check });
							}}
							type="button"
						>
							{check === "gate" ? "Run the gate" : `Run ${check}`}
						</button>
					)),
				)}
			</div>
			{gates.length === 0 ? (
				<p className="text-xs opacity-60">No gate job yet.</p>
			) : (
				<ol aria-label="Gate jobs" className="flex flex-col gap-2">
					{gates.map((job) => (
						<li
							className="flex flex-col gap-1 rounded-lg border border-base-content/20 p-2"
							key={`${job.id}-${job.queued_at}`}
						>
							<div className="flex flex-wrap items-center gap-2 text-xs">
								<span className="font-mono">{job.check}</span>
								<span className="badge badge-ghost badge-sm border-base-content/20">
									{stateWords(job.state)}
								</span>
								<span className="opacity-60">{job.host}</span>
								{job.pull !== "" && (
									<a className="link link-hover" href={job.pull} rel="noreferrer" target="_blank">
										pull
									</a>
								)}
								{(job.state === "waiting" || job.state === "running") && (
									<button
										className="btn btn-xs btn-ghost"
										disabled={busy}
										onClick={() => {
											void act("orch_stop_gate", { job: job.id });
										}}
										type="button"
									>
										Stop
									</button>
								)}
							</div>
							<p className="text-xs opacity-60">
								{job.queued_at === "" ? "" : `Queued ${localTime(job.queued_at)}`}
								{job.ended_at === "" ? "" : ` · ended ${localTime(job.ended_at)}`}
							</p>
							{job.why !== "" && <p className="text-xs text-error">{job.why}</p>}
							{(outputs[job.id] ?? job.output) !== "" ? (
								<pre className="max-h-48 overflow-auto whitespace-pre-wrap text-xs">
									{outputs[job.id] ?? job.output}
								</pre>
							) : (
								ENDED.has(job.state) && (
									<button
										className="btn btn-xs btn-ghost self-start"
										onClick={() => void open(job.id)}
										type="button"
									>
										Show output
									</button>
								)
							)}
						</li>
					))}
				</ol>
			)}
			{tests.length > 0 && (
				<ul aria-label="Found tests" className="flex flex-col gap-1">
					{tests.map((test) => (
						<li className="flex flex-wrap items-center gap-2 text-xs" key={test.id}>
							<span className="font-medium">{test.name}</span>
							<code className="opacity-70">{test.command}</code>
							<span className="opacity-60">{`${test.agent} on ${test.host}`}</span>
							<button
								className="btn btn-xs btn-ghost"
								disabled={busy}
								onClick={() => {
									void act("orch_stop_test", { test: test.id });
								}}
								type="button"
							>
								Stop
							</button>
						</li>
					))}
				</ul>
			)}
		</div>
	);
}
