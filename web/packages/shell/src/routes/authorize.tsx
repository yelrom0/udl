/**
 * Allowing a program to connect (32.9-pages): the hub sends the browser here with the request's
 * id in the address's fragment; the page takes it out at once, keeps it in memory only, and
 * asks the person which workspace and permissions to allow.
 */

import { createFileRoute } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { ScopeChoice } from "../components/ScopeChoice";
import {
	answerOAuthRequest,
	getOAuthRequest,
	type OAuthRequestInfo,
	PeopleError,
	said,
} from "../people/api";
import { takeAuthorizeRequest, usePeople } from "../people/store";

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
		window.history.replaceState(null, "", window.location.pathname + window.location.search);
		const id = takeAuthorizeRequest();
		if (id === null) {
			setProblem("This request has to be started again from the program.");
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
			.catch((error: unknown) => {
				setProblem(said(error));
				if (error instanceof PeopleError && error.code === "does_not_exist") {
					setStage("error");
				}
			})
			.finally(() => setBusy(false));
	};

	const checkAgain = () => {
		if (requestId === null) {
			return;
		}
		setBusy(true);
		setProblem(null);
		void getOAuthRequest(requestId)
			.then((found) => {
				setInfo(found);
				if (found.workspace !== null) {
					setWorkspace(found.workspace);
				} else {
					setWorkspace((current) =>
						found.workspaces.includes(current) ? current : (found.workspaces[0] ?? ""),
					);
				}
				setChosen((current) => {
					const kept = current.filter((scope) => found.scopes.includes(scope));
					return kept.length > 0 ? kept : [...found.scopes];
				});
			})
			.catch((error: unknown) => {
				setProblem(said(error));
				if (error instanceof PeopleError && error.code === "does_not_exist") {
					setStage("error");
				}
			})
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
						{problem ?? "This request has to be started again from the program."}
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

	const namedUnavailable = info.workspace !== null && !info.workspaces.includes(info.workspace);
	const canAllow =
		info.approved && !namedUnavailable && workspace !== "" && chosen.length > 0 && !busy;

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
					<p className="mt-3 text-sm">
						This account has no workspace where it may connect programs. Ask a workspace admin or
						owner to give you the mcp.connect permission.
					</p>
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
				{namedUnavailable ? (
					<output className="mt-3 block text-sm">
						{info.refusal ?? `You are not a member of workspace '${info.workspace}'.`}
					</output>
				) : null}
				{!info.approved ? (
					<output className="mt-3 block text-sm">
						This program is waiting for a hub admin to approve it.
					</output>
				) : null}
				<ScopeChoice scopes={info.scopes} chosen={chosen} onChange={setChosen} name="oauth-scope" />
				<p className="mt-3 text-sm opacity-80">
					You can disconnect this program later on your account page.
				</p>
				{problem === null ? null : (
					<p role="alert" className="mt-3 text-sm text-error">
						{problem}
					</p>
				)}
				{!info.approved || namedUnavailable ? (
					<button
						type="button"
						className="btn btn-outline mt-4 w-full"
						disabled={busy}
						onClick={checkAgain}
					>
						Check again
					</button>
				) : null}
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
