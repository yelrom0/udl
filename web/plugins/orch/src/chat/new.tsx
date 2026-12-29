import { useMemo, useState } from "react";
import type { Runner } from "../model";
import type { StartChat } from "../stores/chat";
import { workspaceHref } from "../workspace";

/** The folder a chat works in: what a person types, or the one it was started in. */
export interface NewChatProps {
	/** The harnesses that answered (an installed one may be chosen). */
	readonly runners: readonly Runner[];
	/** What machines could not be asked, one line each (62.19). */
	readonly problems?: readonly string[];
	/** Whether every machine answered at all (before it has, the form is drawn empty). */
	readonly started: boolean;
	/** The machine and harness of the last chat, preferred when it is still offered (62.19). */
	readonly last?: { readonly host: string; readonly runner: string } | null;
	onStart(request: StartChat): Promise<void>;
}

/** The sign-in this browser last used for a harness on a machine (62.12). */
function rememberedSignIn(host: string, runner: string): string {
	try {
		return localStorage.getItem(`udl.orch.sign-in:${host}:${runner}`) ?? "Default";
	} catch {
		return "Default";
	}
}

function rememberSignIn(host: string, runner: string, name: string): void {
	try {
		localStorage.setItem(`udl.orch.sign-in:${host}:${runner}`, name);
	} catch {
		// (Private mode: the harness remembers its last sign-in on the server.)
	}
}

/** The host a runner is on, once each, in the order udl answered. */
function hostsOf(runners: readonly Runner[]): string[] {
	const seen: string[] = [];
	for (const one of runners) {
		if (!seen.includes(one.host)) {
			seen.push(one.host);
		}
	}
	return seen;
}

/** One machine and harness, as the form names it. */
function keyOf(one: Runner): string {
	return `${one.host}/${one.runner}`;
}

/**
 * A chat with no chat yet (29.12): whose harness, which model, where it runs and which folder it
 * works in. The harness is one of every machine the person may use (62.19), and the folder is the
 * one they type — a chat works where a person works, so udl does not guess it.
 */
export function NewChat({ runners, problems = [], started, last = null, onStart }: NewChatProps) {
	const installed = useMemo(() => runners.filter((one) => one.installed), [runners]);
	const signedIn = useMemo(() => installed.filter((one) => one.signed_in), [installed]);
	const [chosen, setChosen] = useState("");
	const [model, setModel] = useState("");
	const [host, setHost] = useState("");
	const [signIn, setSignIn] = useState("");
	const [directory, setDirectory] = useState("");
	const [starting, setStarting] = useState(false);

	const chosenRunner = chosen === "" ? undefined : signedIn.find((one) => keyOf(one) === chosen);
	const lastRunner =
		last === null
			? undefined
			: signedIn.find((one) => one.host === last.host && one.runner === last.runner);
	const hostRunner = host === "" ? undefined : signedIn.find((one) => one.host === host);
	const picked = chosenRunner ?? (host === "" ? (lastRunner ?? signedIn[0]) : hostRunner);
	const hosts = hostsOf(installed);
	const where = picked?.host ?? (hosts.includes(host) ? host : (hosts[0] ?? "local"));
	const models = picked?.models ?? [];
	const signIns = picked?.sign_ins ?? [];
	const signedInSignIns = signIns.filter((one) => one.signed_in).map((one) => one.name);
	const remembered = rememberedSignIn(where, picked?.runner ?? "");
	const firstSignIn =
		signIns.length === 0
			? "Default"
			: signedInSignIns.includes(remembered)
				? remembered
				: signedInSignIns.includes("Default")
					? "Default"
					: (signedInSignIns[0] ?? "Default");
	const chosenSignIn =
		signIns.length === 0
			? "Default"
			: signIn !== "" && signedInSignIns.includes(signIn)
				? signIn
				: firstSignIn;
	const trouble = useMemo(() => {
		const lines: string[] = [];
		for (const line of problems) {
			if (!lines.includes(line)) {
				lines.push(line);
			}
		}
		for (const one of runners) {
			if (one.installed) {
				continue;
			}
			for (const problem of one.problems) {
				const line = `${one.host}: ${problem}`;
				if (!lines.includes(line)) {
					lines.push(line);
				}
			}
		}
		return lines;
	}, [problems, runners]);
	const noneInstalled = installed.length === 0;
	const nothing = started && noneInstalled && trouble.length === 0;
	const needsSignIn = installed.some((one) => !one.signed_in);

	const start = async (): Promise<void> => {
		if (picked === undefined) {
			return;
		}
		setStarting(true);
		try {
			rememberSignIn(picked.host, picked.runner, chosenSignIn);
			await onStart({
				runner: picked.runner,
				host: picked.host,
				directory: directory.trim(),
				model: model === "" ? "" : model,
				...(chosenSignIn === "Default" ? {} : { sign_in: chosenSignIn }),
			});
		} finally {
			setStarting(false);
		}
	};

	return (
		<form
			className="flex flex-col gap-3 p-3 text-sm"
			aria-label="A new chat"
			onSubmit={(event) => {
				event.preventDefault();
				void start();
			}}
		>
			<p className="opacity-70">
				A chat is your own harness, in a folder of your choosing: it works where you do, and it asks
				you before it acts.
			</p>
			<label className="flex flex-col gap-1">
				<span className="text-xs opacity-70">Harness</span>
				<select
					className="select select-bordered select-sm"
					aria-label="Harness"
					value={picked === undefined ? "" : keyOf(picked)}
					onChange={(event) => {
						const value = event.target.value;
						const pickedOne = installed.find((one) => keyOf(one) === value);
						setChosen(value);
						setHost(pickedOne?.host ?? "");
						setModel("");
						setSignIn("");
					}}
				>
					{noneInstalled && (
						<option value="">
							{started
								? trouble.length > 0
									? "No harness is available"
									: "No harness is installed"
								: "Reading the harnesses…"}
						</option>
					)}
					{!noneInstalled && picked === undefined && (
						<option value="">No harness is signed in</option>
					)}
					{installed.map((one) => (
						<option key={keyOf(one)} value={keyOf(one)} disabled={!one.signed_in}>
							{one.signed_in
								? `${one.runner} on ${one.host}`
								: `${one.runner} on ${one.host} (not signed in)`}
						</option>
					))}
				</select>
			</label>
			{trouble.length > 0 && (
				<p className="text-xs opacity-70">
					{`Some machines could not be asked: ${trouble.join("; ")}`}
				</p>
			)}
			{(needsSignIn || nothing) && (
				<p className="text-xs opacity-70">
					{nothing ? "Set a harness up on " : "Sign in on "}
					<a className="link" href={workspaceHref("/ui/p/orch/")}>
						Machines
					</a>
					.
				</p>
			)}
			<label className="flex flex-col gap-1">
				<span className="text-xs opacity-70">Model</span>
				<select
					className="select select-bordered select-sm"
					aria-label="Model"
					value={model}
					onChange={(event) => {
						setModel(event.target.value);
					}}
				>
					<option value="">The harness's own default</option>
					{models.map((one) => (
						<option key={one.id} value={one.id}>
							{one.name === "" ? one.id : one.name}
						</option>
					))}
				</select>
			</label>
			<label className="flex flex-col gap-1">
				<span className="text-xs opacity-70">Sign-in</span>
				<select
					className="select select-bordered select-sm"
					aria-label="Sign-in"
					value={chosenSignIn}
					onChange={(event) => {
						setSignIn(event.target.value);
					}}
				>
					{signIns.length === 0 ? (
						<option value="Default">Default</option>
					) : (
						signIns.map((one) => (
							<option key={one.name} value={one.name} disabled={!one.signed_in}>
								{one.signed_in ? one.name : `${one.name} (not signed in)`}
							</option>
						))
					)}
				</select>
			</label>
			<label className="flex flex-col gap-1">
				<span className="text-xs opacity-70">Folder</span>
				<input
					className="input input-bordered input-sm font-mono"
					aria-label="Folder"
					placeholder="/work/udl"
					value={directory}
					onChange={(event) => {
						setDirectory(event.target.value);
					}}
				/>
			</label>
			<label className="flex flex-col gap-1">
				<span className="text-xs opacity-70">Host</span>
				<select
					className="select select-bordered select-sm"
					aria-label="Host"
					value={where}
					onChange={(event) => {
						const value = event.target.value;
						setHost(value);
						setChosen("");
						setModel("");
						setSignIn("");
					}}
				>
					{hosts.map((one) => (
						<option key={one} value={one}>
							{one}
						</option>
					))}
					{hosts.length === 0 && <option value="local">local</option>}
				</select>
			</label>
			<button
				type="submit"
				className="btn btn-primary btn-sm self-end"
				disabled={picked === undefined || starting}
			>
				Start the chat
			</button>
		</form>
	);
}
