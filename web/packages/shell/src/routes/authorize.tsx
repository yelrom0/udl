/**
 * Allowing a program to connect (32.9-pages): the hub sends the browser here with the request's
 * id in the address's fragment; the page takes it out at once, keeps it in memory only, and
 * asks the person which workspace and permissions to allow.
 */

import { createFileRoute } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { answerOAuthRequest, getOAuthRequest, type OAuthRequestInfo, said } from "../people/api";
import { scopeLabel } from "../people/oauth";
import { usePeople } from "../people/store";

export const Route = createFileRoute("/authorize")({
	component: AuthorizePage,
});

type Stage = "loading" | "form" | "answered" | "error";

function AuthorizePage() {
	const [requestId, setRequestId] = useState<string | null>(null);
	const [stage, setStage] = useState<Stage>("loading");
	const [problem, setProblem] = useState<string | null>(null);
	const [info, setInfo] = useState<OAuthRequestInfo | null>(null);
	const [workspace, setWorkspace] = useState("");
	const [chosen, setChosen] = useState<string[]>([]);
	const [busy, setBusy] = useState(false);
	const started = useRef(false);
	const oauthAvailable = usePeople((people) => people.oauthAvailable);

	useEffect(() => {
		if (started.current) {
			return;
		}
		started.current = true;
		const raw = window.location.hash.replace(/^#/, "");
		// (The request id is taken out of the address bar at once: no reload, history or copy leaks it.)
		window.history.replaceState(null, "", window.location.pathname + window.location.search);
		if (raw === "") {
			setProblem("This link has no authorization request.");
			setStage("error");
			return;
		}
		let id: string;
		try {
			id = decodeURIComponent(raw);
		} catch {
			setProblem("This link has no authorization request.");
			setStage("error");
			return;
		}
		setRequestId(id);
		void getOAuthRequest(id)
			.then((found) => {
				setInfo(found);
				setWorkspace(found.workspace ?? found.workspaces[0] ?? "");
				setChosen([...found.scopes]);
				setStage("form");
			})
			.catch((error: unknown) => {
				setProblem(said(error));
				setStage("error");
			});
	}, []);

	const toggle = (scope: string) => {
		setChosen((current) =>
			current.includes(scope) ? current.filter((item) => item !== scope) : [...current, scope],
		);
	};

	const answer = (allow: boolean) => {
		if (requestId === null || info === null) {
			return;
		}
		setBusy(true);
		setProblem(null);
		void answerOAuthRequest(
			requestId,
			allow ? { allow: true, workspace, scopes: chosen } : { allow: false },
		)
			.then((redirectTo) => {
				setStage("answered");
				window.location.assign(redirectTo);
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
				<output>Checking this request…</output>
			</div>
		);
	}

	if (stage === "error" || info === null) {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<h1 className="card-title text-xl">Authorization request</h1>
					<p role="alert" className="mt-3 text-error">
						{problem ?? "This authorization request could not be read."}
					</p>
				</div>
			</div>
		);
	}

	if (stage === "answered") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<output>Returning to the program…</output>
				</div>
			</div>
		);
	}

	const canAllow = workspace !== "" && chosen.length > 0 && !busy;

	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<div className="card w-full max-w-md bg-base-200 p-6 shadow">
				<h1 className="card-title text-xl">Allow {info.client_name} to connect?</h1>
				<p className="mt-1 text-sm opacity-80">
					{info.client_name} wants to connect to this hub. The sign-in answer goes to{" "}
					{info.redirect_host}.
				</p>
				{info.local ? (
					<p className="mt-1 text-sm opacity-80">
						The program is on this machine. Only allow this if you just started it yourself.
					</p>
				) : (
					<p role="alert" className="alert alert-warning mt-3 text-sm">
						This program is not on this machine. It will receive the sign-in code through{" "}
						{info.redirect_host}.
					</p>
				)}
				{info.workspace !== null ? (
					<p className="mt-3 text-sm">
						Workspace: <strong>{info.workspace}</strong>
					</p>
				) : info.workspaces.length === 0 ? (
					<p className="mt-3 text-sm">This account has no workspace this program can use.</p>
				) : (
					<div className="mt-3">
						<label className="label" htmlFor="oauth-workspace">
							Workspace
						</label>
						<select
							id="oauth-workspace"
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
