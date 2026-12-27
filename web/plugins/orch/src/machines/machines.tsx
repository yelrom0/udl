/**
 * ----------------
 * - machines.tsx -
 * ----------------
 *
 * The Machines view (29.9): `operationViews` for `orch_list_runners`, so the generated page's
 * Machines group draws a card per host instead of the list's rows — each harness's version and
 * whether it is a version behind, who it is signed in as and on what plan, what is wrong with it,
 * and the buttons that change it: install or update, set up, and sign in through 25.11's relay
 * (the harness's link, a box for the code it wants, and how it went).
 */

import type { JsonObject, JsonValue, OperationViewProps, UIContext } from "@udl/ui-sdk";
import { useCallback, useEffect, useRef, useState } from "react";
import {
	type HarnessState,
	type Machine,
	machinesOf,
	reportOfSignIn,
	runnerProblemsOf,
	type SignInReport,
	type SignInState,
} from "../model";
import { coalesced, onChanges } from "../stores/once";
import { localTime, stateWords } from "../task/tests";

/** The operation a button runs, and what it takes. */
type Act = (name: string, request: JsonObject) => Promise<void>;

/** One gate job as a host's card shows it (63.5). */
interface HostJob {
	readonly id: string;
	readonly task: string;
	readonly agent: string;
	readonly check: string;
	readonly state: string;
	readonly queued_at: string;
	readonly why: string;
}

/** One found test as a host's card shows it (63.5, 63.8). */
interface HostTest {
	readonly id: string;
	readonly host: string;
	readonly task: string;
	readonly name: string;
	readonly command: string;
	readonly agent: string;
}

function hostJobsOf(value: JsonValue | undefined): HostJob[] {
	const answer = (typeof value === "object" && value !== null ? value : {}) as Record<
		string,
		unknown
	>;
	const items = Array.isArray(answer.items) ? answer.items : [];
	return items
		.map((raw) => {
			const one = (typeof raw === "object" && raw !== null ? raw : {}) as Record<string, unknown>;
			const text = (field: unknown): string => (typeof field === "string" ? field : "");
			return {
				id: text(one.id),
				task: text(one.task),
				agent: text(one.agent),
				check: text(one.check),
				state: text(one.state),
				queued_at: text(one.queued_at),
				why: text(one.why),
			};
		})
		.filter((one) => one.state === "waiting" || one.state === "running");
}

function hostTestsOf(value: unknown): HostTest[] {
	const answer = (typeof value === "object" && value !== null ? value : {}) as Record<
		string,
		unknown
	>;
	const items = Array.isArray(answer.items) ? answer.items : [];
	return items.map((raw) => {
		const one = (typeof raw === "object" && raw !== null ? raw : {}) as Record<string, unknown>;
		const text = (field: unknown): string => (typeof field === "string" ? field : "");
		return {
			id: text(one.id),
			host: text(one.host),
			task: text(one.task),
			name: text(one.name),
			command: text(one.command),
			agent: text(one.agent),
		};
	});
}

/** Whether the caller may change runners and sign-ins (the list's own `may_change`). */
function mayChangeOf(value: JsonValue | undefined): boolean {
	const answer = (typeof value === "object" && value !== null ? value : {}) as Record<
		string,
		unknown
	>;
	return answer.may_change !== false;
}

/** One harness's line in its host's card. */
function Harness({
	host,
	harness,
	act,
	onSignIn,
	busy,
	mayChange,
}: {
	readonly host: string;
	readonly harness: HarnessState;
	readonly act: Act;
	readonly onSignIn: (host: string, runner: string, signIn?: string) => void;
	readonly busy: string | null;
	readonly mayChange: boolean;
}) {
	const key = `${host}/${harness.runner}`;
	const working = busy === key;
	return (
		<li className="flex flex-col gap-1 border-base-300 border-t py-2 first:border-t-0">
			<div className="flex items-center gap-2">
				<span className="font-mono text-sm">{harness.runner}</span>
				<span className="text-base-content/60 text-xs">
					{harness.installed ? (harness.version ?? "?") : "not installed"}
				</span>
				{harness.update === null ? null : (
					<span className="badge badge-warning badge-sm">update available</span>
				)}
				<span className="ml-auto text-xs">
					{harness.signed_in
						? `signed in${harness.plan === null ? "" : ` (${harness.plan} plan)`}`
						: "not signed in"}
				</span>
				{harness.account === null ? null : (
					<span className="text-base-content/60 text-xs">as {harness.account}</span>
				)}
				{harness.guards ? null : <span className="badge badge-warning badge-sm">no guards</span>}
			</div>
			{harness.limited_until === null ? null : (
				<p className="text-warning text-xs">out of quota until {harness.limited_until}</p>
			)}
			{harness.problems.map((problem) => (
				<p key={problem} className="text-error text-xs">
					{problem}
				</p>
			))}
			{harness.detail === null ? null : (
				<p className="text-base-content/60 text-xs">{harness.detail}</p>
			)}
			<SignIns
				host={host}
				runner={harness.runner}
				signIns={harness.sign_ins}
				act={act}
				busy={working}
				onSignIn={onSignIn}
				mayChange={mayChange}
			/>
			{mayChange && (
				<div className="flex flex-wrap gap-2">
					{harness.installed ? null : (
						<button
							type="button"
							className="btn btn-xs"
							disabled={working}
							onClick={() => void act("orch_runner_install", { host, runner: harness.runner })}
						>
							Install
						</button>
					)}
					{harness.update === null ? null : (
						<button
							type="button"
							className="btn btn-xs"
							disabled={working}
							onClick={() => void act("orch_runner_install", { host, runner: harness.runner })}
						>
							Update
						</button>
					)}
					<button
						type="button"
						className="btn btn-xs"
						disabled={working}
						onClick={() => void act("orch_runner_setup", { host, runner: harness.runner })}
					>
						Set up
					</button>
					{harness.signed_in ? null : (
						<button
							type="button"
							className="btn btn-xs btn-primary"
							disabled={working}
							onClick={() => onSignIn(host, harness.runner)}
						>
							Sign in
						</button>
					)}
				</div>
			)}
		</li>
	);
}

/** A harness's sign-ins on a host (62.12): each name, account, plan and state, with add, sign
 * in, sign out, rename and remove. */
function SignIns({
	host,
	runner,
	signIns,
	act,
	busy,
	onSignIn,
	mayChange,
}: {
	readonly host: string;
	readonly runner: string;
	readonly signIns: readonly SignInState[];
	readonly act: Act;
	readonly busy: boolean;
	readonly onSignIn: (host: string, runner: string, signIn?: string) => void;
	readonly mayChange: boolean;
}) {
	const [name, setName] = useState("");
	const [renaming, setRenaming] = useState<string | null>(null);
	const [newName, setNewName] = useState("");
	const key = `${host}/${runner}`;
	return (
		<div className="mt-1 flex flex-col gap-1" data-sign-ins={key}>
			{signIns.map((signIn) => (
				<div className="flex flex-wrap items-center gap-2 text-xs" key={signIn.name}>
					<span className="font-mono">{signIn.name}</span>
					<span className="text-base-content/60">
						{signIn.signed_in ? "signed in" : "not signed in"}
					</span>
					{signIn.plan === null ? null : (
						<span className="text-base-content/60">{signIn.plan} plan</span>
					)}
					{signIn.account === null ? null : (
						<span className="text-base-content/60">as {signIn.account}</span>
					)}
					{signIn.agents.length === 0 ? null : (
						<span className="text-base-content/60">used by {signIn.agents.join(", ")}</span>
					)}
					{mayChange && signIn.default
						? null
						: mayChange && (
								<>
									<button
										type="button"
										className="btn btn-ghost btn-xs"
										disabled={busy}
										onClick={() => {
											setRenaming(signIn.name);
											setNewName(signIn.name);
										}}
									>
										Rename {signIn.name}
									</button>
									<button
										type="button"
										className="btn btn-ghost btn-xs"
										disabled={busy}
										onClick={() =>
											void act("orch_remove_sign_in", { host, runner, name: signIn.name })
										}
									>
										Remove {signIn.name}
									</button>
								</>
							)}
					{mayChange &&
						(signIn.signed_in ? (
							<button
								type="button"
								className="btn btn-ghost btn-xs"
								disabled={busy}
								onClick={() =>
									void act("orch_runner_logout", {
										host,
										runner,
										sign_in: signIn.name,
										confirm: signIn.name === "Default" ? key : `${key}/${signIn.name}`,
									})
								}
							>
								Sign out {signIn.name}
							</button>
						) : (
							<button
								type="button"
								className="btn btn-ghost btn-xs"
								disabled={busy}
								onClick={() =>
									onSignIn(host, runner, signIn.name === "Default" ? undefined : signIn.name)
								}
							>
								Sign in as {signIn.name}
							</button>
						))}
					{mayChange && renaming === signIn.name ? (
						<>
							<input
								className="input input-bordered input-xs"
								aria-label={`New name for ${signIn.name}`}
								value={newName}
								onChange={(event) => setNewName(event.target.value)}
							/>
							<button
								type="button"
								className="btn btn-xs"
								disabled={busy || newName.trim() === ""}
								onClick={() => {
									void act("orch_rename_sign_in", {
										host,
										runner,
										name: signIn.name,
										new_name: newName.trim(),
									});
									setRenaming(null);
								}}
							>
								Save name for {signIn.name}
							</button>
						</>
					) : null}
				</div>
			))}
			{mayChange && (
				<div className="flex flex-wrap items-center gap-2">
					<input
						className="input input-bordered input-xs"
						aria-label={`New sign-in name for ${key}`}
						placeholder="Add a sign-in"
						value={name}
						onChange={(event) => setName(event.target.value)}
					/>
					<button
						type="button"
						className="btn btn-xs"
						disabled={busy || name.trim() === ""}
						onClick={() => {
							void act("orch_add_sign_in", { host, runner, name: name.trim() });
							setName("");
						}}
					>
						Add a sign-in
					</button>
				</div>
			)}
		</div>
	);
}

/** The relay, drawn while a sign-in runs: what the harness printed, and what it wants back. */
function Relay({
	signIn,
	act,
	onDone,
	onClose,
}: {
	readonly signIn: SignInReport;
	readonly act: Act;
	readonly onDone: () => void;
	readonly onClose: () => void;
}) {
	const [code, setCode] = useState("");
	const [said, setSaid] = useState<string | null>(null);

	useEffect(() => {
		if (!signIn.done) {
			return undefined;
		}
		if (signIn.ok === true) {
			onDone();
		} else if (signIn.ok === false) {
			setSaid("It ended without signing in.");
		}
		return undefined;
	}, [signIn, onDone]);

	// (The harness's output, not a page's: stop at what a URL cannot hold — a colour reset is a
	// control character, which is not whitespace — and drop the punctuation a sentence ends it
	// with.)
	const link =
		/https?:\/\/[^\s<>"'\p{Cc}]+/u.exec(signIn.prompt)?.[0]?.replace(/[.,;:!?)\]}]+$/, "") ?? null;
	return (
		<div className="mt-2 rounded-box border border-base-300 p-2">
			<p className="text-sm whitespace-pre-wrap">{signIn.prompt}</p>
			{link === null ? null : (
				<a className="btn btn-sm mt-1" href={link} target="_blank" rel="noopener noreferrer">
					Open the link
				</a>
			)}
			{signIn.command === null ? null : (
				<code className="mt-1 block text-xs">{signIn.command}</code>
			)}
			{signIn.expects === "code" ? (
				<div className="mt-2 flex items-end gap-2">
					<label className="form-control w-full">
						<span className="label-text text-xs">Code</span>
						<input
							className="input input-bordered input-sm w-full"
							value={code}
							onChange={(event) => setCode(event.target.value)}
						/>
					</label>
					<button
						type="button"
						className="btn btn-sm"
						disabled={code.trim() === ""}
						onClick={() => void act("orch_runner_login_reply", { id: signIn.id, text: code })}
					>
						Send
					</button>
				</div>
			) : null}
			<div className="mt-2 flex gap-2">
				<button
					type="button"
					className="btn btn-xs"
					onClick={() => void act("orch_runner_login_status", { id: signIn.id })}
				>
					Check
				</button>
				<button type="button" className="btn btn-ghost btn-xs" onClick={onClose}>
					Close
				</button>
			</div>
			{said === null ? null : <p className="text-error text-xs">{said}</p>}
		</div>
	);
}

/**
 * The Machines view: the hosts, each with its harnesses. It reads the list itself (the operation
 * is `orch_list_runners`) and reads it again after anything that changes a harness, so a card says
 * what is now true rather than what was.
 */
export function Machines({ ctx, run }: OperationViewProps & { readonly ctx: UIContext }) {
	const [answered, setAnswered] = useState<JsonValue | undefined>(undefined);
	const [busy, setBusy] = useState<string | null>(null);
	const [signIn, setSignIn] = useState<SignInReport | null>(null);
	const [jobs, setJobs] = useState<Record<string, HostJob[]>>({});
	const [tests, setTests] = useState<HostTest[]>([]);
	const reads = useRef<ReturnType<typeof coalesced> | null>(null);
	const closeRelay = useCallback(() => setSignIn(null), []);

	const read = useCallback(
		async (fresh = false) => {
			const answer = await run(fresh ? { fresh: true } : {});
			setAnswered(answer);
			const hosts = machinesOf(answer).map((one) => one.host);
			const listed = await Promise.all(
				hosts.map(async (host) => {
					try {
						return [host, hostJobsOf(await ctx.call("orch_gates", { host, limit: 50 }))] as const;
					} catch {
						return [host, []] as const;
					}
				}),
			);
			setJobs(Object.fromEntries(listed));
			try {
				const found = await ctx.call("orch_list_tests", { limit: 50 });
				const raw = (typeof found === "object" && found !== null ? found : {}) as Record<
					string,
					unknown
				>;
				const items = Array.isArray(raw.items) ? raw.items : [];
				const hostsOfTests = new Map<string, HostTest[]>();
				for (const item of items) {
					const one = (typeof item === "object" && item !== null ? item : {}) as Record<
						string,
						unknown
					>;
					const host = typeof one.host === "string" ? one.host : "";
					const parsed = hostTestsOf({ items: [one] })[0];
					if (parsed !== undefined) {
						hostsOfTests.set(host, [...(hostsOfTests.get(host) ?? []), parsed]);
					}
				}
				setTests([...hostsOfTests.values()].flat());
			} catch {
				setTests([]);
			}
		},
		[ctx, run],
	);

	useEffect(() => {
		let stopped = false;
		const current = coalesced(
			async () => {
				if (!stopped) {
					await read();
				}
			},
			undefined,
			true,
		);
		reads.current = current;
		const unsubscribe = onChanges(
			ctx,
			[
				"orch_gate_job",
				"orch_host_issue",
				"orch_agent",
				"orch_model_outage",
				"orch_usage_alert",
				"sign_in",
				"host",
			],
			() => "",
			() => {
				void current.ask();
			},
		);
		void current.ask();
		return () => {
			stopped = true;
			current.stop();
			if (reads.current === current) {
				reads.current = null;
			}
			unsubscribe();
		};
	}, [ctx, read]);

	const act = useCallback(
		async (name: string, request: JsonObject) => {
			const key = `${String(request.host ?? "")}/${String(request.runner ?? "")}`;
			setBusy(key);
			try {
				const answer = await ctx.call(name, request);
				if (name === "orch_runner_login") {
					setSignIn(reportOfSignIn(answer));
					return;
				}
				if (name === "orch_runner_login_reply") {
					// (The code is in: ask how it is going, since it may finish now.)
					setSignIn(reportOfSignIn(answer));
					const after = reportOfSignIn(
						await ctx.call("orch_runner_login_status", { id: String(request.id ?? "") }),
					);
					setSignIn(after);
					if (after?.done === true) {
						await (reads.current === null ? read() : reads.current.ask());
					}
					return;
				}
				if (name === "orch_runner_login_status") {
					const next = reportOfSignIn(answer);
					setSignIn(next);
					if (next?.done === true) {
						await (reads.current === null ? read() : reads.current.ask());
					}
					return;
				}
				ctx.toast(`${name === "orch_runner_install" ? "Installed" : "Set up"} ${key}`, "success");
				void (reads.current === null ? read() : reads.current.ask());
			} catch (error) {
				ctx.toast(error instanceof Error ? error.message : String(error), "error");
				void (reads.current === null ? read() : reads.current.ask());
			} finally {
				setBusy(null);
			}
		},
		[ctx, read],
	);

	// (While a sign-in runs, ask how it is going: a browser sign-in finishes on its own, and the
	// harness says so when it is asked. Keyed by the attempt's id and whether it has ended, so the
	// answers it brings do not ask again in a loop.)
	const attemptId = signIn?.id ?? null;
	const ended = signIn?.done ?? false;
	useEffect(() => {
		if (attemptId === null || ended) {
			return undefined;
		}
		let live = true;
		const check = async (): Promise<void> => {
			try {
				const next = reportOfSignIn(await ctx.call("orch_runner_login_status", { id: attemptId }));
				if (!live || next === null) {
					return;
				}
				setSignIn(next);
				if (next.done) {
					await read();
				}
			} catch (error) {
				// (The attempt expired, or the host went away: said once, and the asking stops.)
				if (!live) {
					return;
				}
				ctx.toast(error instanceof Error ? error.message : String(error), "error");
				// (Ended, so the asking stops: the attempt is gone, and there is nothing to ask.)
				setSignIn((previous) =>
					previous === null ? null : { ...previous, done: true, ok: false },
				);
			}
		};
		void check();
		const timer = setInterval(() => void check(), 2_000);
		return () => {
			live = false;
			clearInterval(timer);
		};
	}, [ctx, read, attemptId, ended]);

	const machines: Machine[] = machinesOf(answered);
	const problems = runnerProblemsOf(answered);
	const mayChange = mayChangeOf(answered);

	return (
		<div className="card bg-base-100 shadow-sm" data-machines="">
			<div className="card-body gap-2 p-4">
				<div className="flex items-center gap-2">
					<h3 className="card-title text-base">Machines</h3>
					<span className="text-base-content/60 text-xs">
						{machines.length} {machines.length === 1 ? "host" : "hosts"}
					</span>
					<button
						type="button"
						className="btn btn-ghost btn-xs ml-auto"
						onClick={() => void read(true)}
					>
						Refresh
					</button>
				</div>
				{answered === undefined ? <p className="text-base-content/60 text-sm">Reading…</p> : null}
				{machines.map((machine) => (
					<section key={machine.host} className="rounded-box border border-base-300 p-2">
						<div className="flex items-center gap-2">
							<h4 className="font-semibold text-sm">{machine.host}</h4>
							<span className="text-base-content/60 text-xs">
								{machine.harnesses.length}{" "}
								{machine.harnesses.length === 1 ? "harness" : "harnesses"}
							</span>
						</div>
						<ul className="mt-1">
							{machine.harnesses.map((harness) => (
								<Harness
									key={harness.runner}
									host={machine.host}
									harness={harness}
									act={act}
									busy={busy}
									mayChange={mayChange}
									onSignIn={(host, runner, signIn) =>
										void act(
											"orch_runner_login",
											signIn === undefined ? { host, runner } : { host, runner, sign_in: signIn },
										)
									}
								/>
							))}
						</ul>
						{(jobs[machine.host] ?? []).length > 0 ? (
							<div className="mt-2">
								<h5 className="text-xs font-semibold">Jobs</h5>
								<ol aria-label={`${machine.host} jobs`} className="flex flex-col gap-1">
									{(jobs[machine.host] ?? [])
										.slice()
										.sort((a, b) =>
											a.state === b.state
												? a.queued_at.localeCompare(b.queued_at)
												: a.state === "running"
													? -1
													: 1,
										)
										.map((job) => (
											<li className="flex flex-wrap items-center gap-2 text-xs" key={job.id}>
												<span className="badge badge-ghost badge-sm border-base-content/20">
													{stateWords(job.state)}
												</span>
												<span className="font-mono">{job.task}</span>
												<span>{job.agent}</span>
												<span className="opacity-70">{job.check}</span>
												{job.queued_at !== "" && (
													<span className="opacity-60">{`queued ${localTime(job.queued_at)}`}</span>
												)}
												{job.why !== "" && <span className="text-error">{job.why}</span>}
												<button
													className="btn btn-xs btn-ghost"
													disabled={busy !== null}
													onClick={() => void act("orch_stop_gate", { job: job.id })}
													type="button"
												>
													Stop
												</button>
											</li>
										))}
								</ol>
							</div>
						) : null}
						{tests.filter((test) => test.host === machine.host).length > 0 ? (
							<div className="mt-2">
								<h5 className="text-xs font-semibold">Found tests</h5>
								<ul aria-label={`${machine.host} found tests`} className="flex flex-col gap-1">
									{tests
										.filter((test) => test.host === machine.host)
										.map((test) => (
											<li className="flex flex-wrap items-center gap-2 text-xs" key={test.id}>
												<span className="font-mono">{test.task}</span>
												<span>{test.name}</span>
												<code className="opacity-70">{test.command}</code>
												<button
													className="btn btn-xs btn-ghost"
													disabled={busy !== null}
													onClick={() => void act("orch_stop_test", { test: test.id })}
													type="button"
												>
													Stop
												</button>
											</li>
										))}
								</ul>
							</div>
						) : null}
						{signIn !== null && signIn.host === machine.host ? (
							<Relay
								key={signIn.id}
								signIn={signIn}
								act={act}
								onDone={closeRelay}
								onClose={closeRelay}
							/>
						) : null}
					</section>
				))}
				{problems.length === 0 ? null : (
					<div className="text-base-content/60 text-xs">
						{problems.map((problem) => (
							<p key={problem}>{problem}</p>
						))}
					</div>
				)}
			</div>
		</div>
	);
}

export default Machines;

/** The props `react()` draws it with: the operation's, and the shell's context. */
export type MachinesProps = OperationViewProps & { readonly ctx: UIContext };
