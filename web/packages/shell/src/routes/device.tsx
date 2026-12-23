/**
 * The device-code page (32.9-pages): `udl login` prints an address and a code; the person opens
 * the page (the code may already be in the address's fragment, taken out at once) and allows
 * or denies the program for a workspace.
 */

import { createFileRoute } from "@tanstack/react-router";
import { useCallback, useEffect, useRef, useState } from "react";
import { answerDevice, type DevicePageInfo, getDevicePage, said } from "../people/api";
import { scopeLabel } from "../people/oauth";
import { usePeople } from "../people/store";

export const Route = createFileRoute("/device")({
	component: DevicePage,
});

type Stage = "enter" | "loading" | "form" | "done" | "error";

function DevicePage() {
	const [stage, setStage] = useState<Stage>("enter");
	const [problem, setProblem] = useState<string | null>(null);
	const [codeInput, setCodeInput] = useState("");
	const [activeCode, setActiveCode] = useState("");
	const [info, setInfo] = useState<DevicePageInfo | null>(null);
	const [workspace, setWorkspace] = useState("");
	const [chosen, setChosen] = useState<string[]>([]);
	const [outcome, setOutcome] = useState<"approved" | "denied" | null>(null);
	const [busy, setBusy] = useState(false);
	const started = useRef(false);
	const oauthAvailable = usePeople((people) => people.oauthAvailable);

	const lookup = useCallback((code: string) => {
		const given = code.trim();
		if (given === "") {
			return;
		}
		setStage("loading");
		setProblem(null);
		void getDevicePage(given)
			.then((found) => {
				setActiveCode(given);
				setInfo(found);
				setWorkspace(found.workspaces[0] ?? "");
				setChosen([...found.scopes]);
				setStage("form");
			})
			.catch((error: unknown) => {
				setProblem(said(error));
				setStage("error");
			});
	}, []);

	useEffect(() => {
		if (started.current) {
			return;
		}
		started.current = true;
		const raw = window.location.hash.replace(/^#/, "");
		// (The code is taken out of the address bar at once: no reload, history or copy leaks it.)
		window.history.replaceState(null, "", window.location.pathname + window.location.search);
		if (raw !== "") {
			let given = raw;
			try {
				given = decodeURIComponent(raw);
			} catch {
				given = raw;
			}
			if (given !== "") {
				setCodeInput(given);
				lookup(given);
			}
		}
	}, [lookup]);

	const toggle = (scope: string) => {
		setChosen((current) =>
			current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope],
		);
	};

	const answer = (allow: boolean) => {
		if (activeCode === "" || info === null) {
			return;
		}
		setBusy(true);
		setProblem(null);
		void answerDevice(
			activeCode,
			allow ? { allow: true, workspace, scopes: chosen } : { allow: false },
		)
			.then((status) => {
				setOutcome(status === "approved" ? "approved" : "denied");
				setStage("done");
			})
			.catch((error: unknown) => setProblem(said(error)))
			.finally(() => setBusy(false));
	};

	if (oauthAvailable === false) {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<h1 className="card-title text-xl">Connect a program</h1>
					<p className="mt-3">
						Browser sign-in is turned off on this hub. Use a personal access token instead.
					</p>
				</div>
			</div>
		);
	}

	if (stage === "loading") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<output>Checking the code…</output>
			</div>
		);
	}

	if (stage === "error") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<h1 className="card-title text-xl">Connect a program</h1>
					<p role="alert" className="mt-3 text-error">
						{problem ?? "This code is not valid or has expired."}
					</p>
				</div>
			</div>
		);
	}

	if (stage === "done") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<h1 className="card-title text-xl">Connect a program</h1>
					<output className="mt-3">
						{outcome === "approved"
							? "Approved. You can return to the program."
							: "Denied. The program was not allowed in."}
					</output>
				</div>
			</div>
		);
	}

	if (stage === "enter" || info === null) {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<h1 className="card-title text-xl">Connect a program</h1>
					<form
						className="mt-4 space-y-3"
						onSubmit={(event) => {
							event.preventDefault();
							lookup(codeInput);
						}}
					>
						<div>
							<label className="label" htmlFor="device-code">
								Code
							</label>
							<input
								id="device-code"
								className="input w-full"
								autoComplete="one-time-code"
								value={codeInput}
								onChange={(event) => setCodeInput(event.target.value)}
							/>
						</div>
						<button
							type="submit"
							className="btn btn-primary w-full"
							disabled={codeInput.trim() === ""}
						>
							Continue
						</button>
					</form>
				</div>
			</div>
		);
	}

	const canAllow = workspace !== "" && chosen.length > 0 && !busy;

	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<div className="card w-full max-w-md bg-base-200 p-6 shadow">
				<h1 className="card-title text-xl">Allow {info.name} to sign in?</h1>
				<p className="mt-1 text-sm opacity-80">
					{info.client_name} wants to connect to this hub as {info.name}. Only allow this if this
					code is on your own screen.
				</p>
				{info.workspaces.length === 0 ? (
					<p className="mt-3 text-sm">This account has no workspace this program can use.</p>
				) : (
					<div className="mt-3">
						<label className="label" htmlFor="device-workspace">
							Workspace
						</label>
						<select
							id="device-workspace"
							className="select w-full"
							value={workspace}
							onChange={(event) => setWorkspace(event.target.value)}
						>
							{info.workspaces.map((name) => (
								<option key={name} value={name}>
									{name}
								</option>
							))}
						</select>
					</div>
				)}
				<fieldset className="mt-3">
					<legend className="label">Permissions</legend>
					<div className="flex flex-wrap gap-4">
						{info.scopes.map((scope) => (
							<label key={scope} className="flex items-center gap-2 text-sm">
								<input
									type="checkbox"
									className="checkbox checkbox-sm"
									checked={chosen.includes(scope)}
									onChange={() => toggle(scope)}
								/>
								{scopeLabel(scope)}
							</label>
						))}
					</div>
				</fieldset>
				<p className="mt-3 text-sm opacity-80">
					You can disconnect this program later on your account page.
				</p>
				{problem === null ? null : (
					<p role="alert" className="mt-3 text-sm text-error">
						{problem}
					</p>
				)}
				<div className="mt-4 flex flex-col gap-2 sm:flex-row">
					<button
						type="button"
						className="btn btn-primary flex-1"
						disabled={!canAllow}
						onClick={() => answer(true)}
					>
						Allow
					</button>
					<button
						type="button"
						className="btn btn-outline flex-1"
						disabled={busy}
						onClick={() => answer(false)}
					>
						Don't allow
					</button>
				</div>
			</div>
		</div>
	);
}
