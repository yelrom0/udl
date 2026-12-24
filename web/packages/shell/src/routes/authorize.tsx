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

type Stage = "loading" | "form" | "almost" | "answered" | "error";

function clockText(seconds: number): string {
	const minutes = Math.floor(seconds / 60);
	return `${minutes}:${String(seconds % 60).padStart(2, "0")}`;
}

function AuthorizePage() {
	const [requestId, setRequestId] = useState<string | null>(null);
	const [stage, setStage] = useState<Stage>("loading");
	const [problem, setProblem] = useState<string | null>(null);
	const [info, setInfo] = useState<OAuthRequestInfo | null>(null);
	const [workspace, setWorkspace] = useState("");
	const [chosen, setChosen] = useState<string[]>([]);
	const [busy, setBusy] = useState(false);
	// The address holds a secret: it lives in this page's memory only, never in the address bar,
	// the history or the browser's storage, and it goes when the page is left or the time is over
	// (32.33).
	const [almost, setAlmost] = useState<{
		address: string | null;
		deadline: number | null;
		allowed: boolean;
	} | null>(null);
	const [remaining, setRemaining] = useState(0);
	const [copied, setCopied] = useState(false);
	const [copyProblem, setCopyProblem] = useState<string | null>(null);
	const field = useRef<HTMLInputElement | null>(null);
	const started = useRef(false);
	const oauthAvailable = usePeople((people) => people.oauthAvailable);

	useEffect(() => {
		if (almost === null || almost.deadline === null) {
			return;
		}
		const deadline = almost.deadline;
		const tick = () => {
			const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
			setRemaining(left);
			if (left <= 0) {
				setAlmost((current) =>
					current === null || current.address === null
						? current
						: { address: null, deadline: null, allowed: current.allowed },
				);
			}
		};
		tick();
		const timer = window.setInterval(tick, 250);
		return () => window.clearInterval(timer);
	}, [almost]);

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
			.then((answered) => {
				if (info.local) {
					// A program on this computer may be running on another computer over SSH: stay
					// on udl and offer the address to copy instead of sending the browser to a
					// localhost page that may not load there.
					setAlmost({
						address: answered.redirectTo,
						deadline: answered.expiresIn > 0 ? Date.now() + answered.expiresIn * 1000 : null,
						allowed: allow,
					});
					setRemaining(answered.expiresIn);
					setCopied(false);
					setCopyProblem(null);
					setStage("almost");
					return;
				}
				setStage("answered");
				window.location.assign(answered.redirectTo);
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

	if (stage === "almost" && almost !== null) {
		const copy = () => {
			const address = almost.address;
			if (address === null) {
				return;
			}
			const byHand = () => {
				const input = field.current;
				if (input !== null) {
					input.focus();
					input.select();
					input.setSelectionRange(0, input.value.length);
				}
				setCopyProblem("Could not copy. The address is selected: copy it by hand.");
			};
			if (navigator.clipboard === undefined) {
				byHand();
				return;
			}
			navigator.clipboard
				.writeText(address)
				.then(() => setCopied(true))
				.catch(byHand);
		};
		const ways = (
			<>
				<div className="mt-4">
					<h2 className="font-semibold">On this computer</h2>
					{almost.address === null ? (
						<p className="mt-1 text-sm">
							This sign-in took too long. Start it again in {info.client_name}.
						</p>
					) : (
						<>
							<a
								className="btn btn-primary mt-2 w-full"
								href={almost.address}
								target="_blank"
								rel="noopener noreferrer"
							>
								Continue to {info.client_name}
							</a>
							{almost.allowed ? (
								<p className="mt-2 text-sm">
									Did the page not load? Then {info.client_name} runs on another computer: copy the
									address below.
								</p>
							) : null}
						</>
					)}
				</div>
				{almost.address === null ? null : (
					<div className="mt-4">
						<h2 className="font-semibold">On another computer, for example over SSH</h2>
						<p className="mt-1 text-sm">Copy this address and paste it into the terminal there.</p>
						<label className="label" htmlFor="oauth-address">
							Address to paste into the terminal
						</label>
						<input
							id="oauth-address"
							ref={field}
							className="input input-bordered w-full font-mono text-xs"
							readOnly
							value={almost.address}
						/>
						<p className="mt-2 text-sm text-warning">
							Whoever has this address can connect as you. Paste it only into a terminal where you
							started this sign-in yourself, and never send it to anyone.
						</p>
						{copyProblem === null ? null : (
							<p role="alert" className="mt-2 text-sm text-error">
								{copyProblem}
							</p>
						)}
						<div className="mt-2 flex flex-col gap-2 sm:flex-row">
							<button type="button" className="btn btn-outline flex-1" onClick={copy}>
								{copied ? "Copied" : "Copy"}
							</button>
						</div>
						{almost.deadline === null ? null : (
							<p className="mt-3 text-sm opacity-80">
								This address works for {clockText(remaining)}.
							</p>
						)}
					</div>
				)}
			</>
		);
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					{almost.allowed ? (
						<>
							<h1 className="card-title text-xl">Where is {info.client_name} running?</h1>
							{ways}
						</>
					) : (
						<>
							<h1 className="card-title text-xl">Not allowed</h1>
							<p className="mt-2">{info.client_name} gets no access. You can close this page.</p>
							<div className="mt-3 text-sm">{ways}</div>
						</>
					)}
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
				) : info.workspaces.length > 0 ? (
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
				) : null}
				{info.refusal !== null ? (
					<output className="mt-3 block text-sm">{info.refusal}</output>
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
