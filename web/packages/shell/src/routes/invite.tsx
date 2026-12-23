/**
 * Accepting an invitation (32.4). The token lives in the URL's fragment; the page reads it once
 * and takes it out of the address bar, keeps it in memory only, and never writes it (or any
 * secret) to storage. A person chooses a passkey or a password and authenticator app; recovery
 * codes are shown only after the account is confirmed.
 */

import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import {
	acceptPasswordInvite,
	finishPasskeyInvite,
	type InviteInfo,
	lookupInvite,
	said,
	startPasskeyInvite,
	startPasswordInvite,
} from "../people/api";
import { QrCode } from "../people/QrCode";
import { RecoveryCodes } from "../people/RecoveryCodes";
import { usePeople } from "../people/store";
import { totpAddress } from "../people/totp";
import { createPasskey, passkeysSupported } from "../people/webauthn";
import { session } from "../stores/session";

export const Route = createFileRoute("/invite")({
	component: InvitePage,
});

type Stage = "loading" | "choose" | "password" | "recovery" | "error";

// (The layout swaps when the session becomes signed in, which remounts this page after the
// address bar has been cleaned: the token is kept here, in memory only, until the page leaves.)
let heldToken: string | null = null;
let heldAccepted = false;

function InvitePage() {
	const navigate = useNavigate();
	const [stage, setStage] = useState<Stage>("loading");
	const [token, setToken] = useState<string | null>(null);
	const [invite, setInvite] = useState<InviteInfo | null>(null);
	const [problem, setProblem] = useState<string | null>(null);
	const [handle, setHandle] = useState("");
	const [displayName, setDisplayName] = useState("");
	const [secret, setSecret] = useState<string | null>(null);
	const [password, setPassword] = useState("");
	const [code, setCode] = useState("");
	const [codes, setCodes] = useState<readonly string[]>([]);
	const [busy, setBusy] = useState(false);
	const started = useRef(false);

	useEffect(() => {
		if (started.current) {
			return;
		}
		started.current = true;
		// (Leaving the page drops the token, except during the remount after signing in.)
		const leave = () => {
			if (!heldAccepted) {
				heldToken = null;
			}
		};
		const given = window.location.hash.replace(/^#/, "");
		if (given !== "") {
			heldToken = given;
			heldAccepted = false;
		}
		const token = given !== "" ? given : heldToken;
		// (The token is taken out of the address bar at once: no reload, history or copy leaks it.)
		window.history.replaceState(null, "", window.location.pathname + window.location.search);
		if (token !== null && token !== "" && heldAccepted) {
			// (The page was remounted as the session became signed in: the invitation is used.)
			void navigate({ to: "/account" }).then(() => {
				heldToken = null;
				heldAccepted = false;
			});
			return leave;
		}
		if (token === null || token === "") {
			setProblem("This invitation link has no token.");
			setStage("error");
			return leave;
		}
		setToken(token);
		void lookupInvite(token)
			.then((found) => {
				setInvite(found);
				setStage("choose");
			})
			.catch((error: unknown) => {
				heldToken = null;
				heldAccepted = false;
				setProblem(said(error));
				setStage("error");
			});
		return leave;
	}, [navigate]);

	const beginPassword = () => {
		if (token === null) {
			return;
		}
		if (handle.trim() === "") {
			setProblem("Enter a handle first.");
			return;
		}
		setBusy(true);
		setProblem(null);
		void startPasswordInvite(token)
			.then((answer) => {
				setSecret(answer.secret);
				setStage("password");
			})
			.catch((error: unknown) => setProblem(said(error)))
			.finally(() => setBusy(false));
	};

	const acceptPassword = () => {
		if (token === null) {
			return;
		}
		if (handle.trim() === "") {
			setProblem("Enter a handle first.");
			return;
		}
		setBusy(true);
		setProblem(null);
		void acceptPasswordInvite({
			token,
			handle: handle.trim(),
			display_name: displayName.trim() || handle.trim(),
			password,
			code,
		})
			.then((answer) => {
				// (The layout changes when the session becomes signed in; wait until the codes
				// are acknowledged, or the page would remount and lose them before they are read.)
				setCodes(answer.recovery_codes);
				setStage("recovery");
			})
			.catch((error: unknown) => setProblem(said(error)))
			.finally(() => setBusy(false));
	};

	const acceptPasskey = () => {
		if (token === null) {
			return;
		}
		if (handle.trim() === "") {
			setProblem("Enter a handle first.");
			return;
		}
		if (!passkeysSupported()) {
			setProblem("This browser can't use passkeys. Use a password and authenticator app instead.");
			return;
		}
		setBusy(true);
		setProblem(null);
		void (async () => {
			const started = await startPasskeyInvite(
				token,
				handle.trim(),
				displayName.trim() || handle.trim(),
			);
			const result = await createPasskey(started.options);
			if (result.kind === "cancelled") {
				setProblem(
					"Passkey setup was cancelled. Choose a passkey or a password and authenticator app.",
				);
				return;
			}
			if (result.kind === "unsupported") {
				setProblem(
					"This browser can't use passkeys. Use a password and authenticator app instead.",
				);
				return;
			}
			await finishPasskeyInvite(token, result.credential, "Passkey");
			heldAccepted = true;
			usePeople.getState().setPerson(false);
			session.setState({ state: "signed-in" });
			void navigate({ to: "/account" }).then(() => {
				heldToken = null;
				heldAccepted = false;
			});
		})()
			.catch((error: unknown) => setProblem(said(error)))
			.finally(() => setBusy(false));
	};

	if (stage === "loading") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<output>Reading your invitation…</output>
			</div>
		);
	}

	if (stage === "error") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<h1 className="card-title text-xl">Invitation</h1>
					<p role="alert" className="mt-3 text-error">
						{problem}
					</p>
				</div>
			</div>
		);
	}

	if (stage === "recovery") {
		return (
			<div className="mx-auto w-full max-w-2xl p-4">
				<h1 className="mb-4 text-2xl font-bold">You're in</h1>
				<RecoveryCodes
					codes={codes}
					onDone={() => {
						heldAccepted = true;
						usePeople.getState().setPerson(false);
						session.setState({ state: "signed-in" });
						void navigate({ to: "/account" }).then(() => {
							heldToken = null;
							heldAccepted = false;
						});
					}}
				/>
			</div>
		);
	}

	return (
		<div className="mx-auto flex min-h-screen w-full max-w-2xl items-center justify-center p-4">
			<div className="card w-full bg-base-200 p-6 shadow">
				{invite === null ? null : (
					<>
						<h1 className="card-title text-2xl">Join {invite.workspace}</h1>
						<p className="mt-1 text-sm opacity-75">
							You've been invited to {invite.workspace} as {invite.role} ({invite.email}).
						</p>
					</>
				)}

				{stage === "choose" ? (
					<div className="mt-4 space-y-4">
						<div>
							<label className="label" htmlFor="invite-handle">
								Handle
							</label>
							<input
								id="invite-handle"
								className="input w-full"
								autoComplete="username"
								value={handle}
								onChange={(event) => setHandle(event.target.value)}
							/>
						</div>
						<div>
							<label className="label" htmlFor="invite-name">
								Name
							</label>
							<input
								id="invite-name"
								className="input w-full"
								autoComplete="name"
								value={displayName}
								onChange={(event) => setDisplayName(event.target.value)}
							/>
						</div>
						{problem === null ? null : (
							<p role="alert" className="text-sm text-error">
								{problem}
							</p>
						)}
						<div className="flex flex-col gap-2 sm:flex-row">
							<button
								type="button"
								className="btn btn-primary flex-1"
								disabled={busy}
								onClick={acceptPasskey}
							>
								Use a passkey (recommended)
							</button>
							<button
								type="button"
								className="btn btn-outline flex-1"
								disabled={busy}
								onClick={beginPassword}
							>
								Use a password and authenticator app
							</button>
						</div>
						{passkeysSupported() ? null : (
							<p className="text-xs opacity-70">
								This browser can't use passkeys. Use a password and authenticator app instead.
							</p>
						)}
					</div>
				) : (
					<div className="mt-4 space-y-4">
						<div>
							<label className="label" htmlFor="invite-handle">
								Handle
							</label>
							<input
								id="invite-handle"
								className="input w-full"
								autoComplete="username"
								value={handle}
								onChange={(event) => setHandle(event.target.value)}
							/>
						</div>
						{secret === null ? null : (
							<div className="space-y-2">
								<p className="text-sm">
									Scan this QR code with your authenticator app, or enter the secret by hand.
								</p>
								{handle.trim() === "" ? (
									<p className="text-sm opacity-75">Enter your handle above to see your QR code.</p>
								) : (
									<div className="flex flex-col items-start gap-3 sm:flex-row">
										<QrCode
											text={totpAddress(handle, secret)}
											label={`QR code for ${handle}'s authenticator app`}
										/>
										<div className="min-w-0">
											<p className="text-xs opacity-70">Secret</p>
											<code className="break-all rounded-box bg-base-100 px-2 py-1 text-sm">
												{secret}
											</code>
										</div>
									</div>
								)}
							</div>
						)}
						<div>
							<label className="label" htmlFor="invite-password">
								Password
							</label>
							<input
								id="invite-password"
								className="input w-full"
								type="password"
								autoComplete="new-password"
								value={password}
								onChange={(event) => setPassword(event.target.value)}
							/>
							<p className="mt-1 text-xs opacity-60">At least 8 characters.</p>
						</div>
						<div>
							<label className="label" htmlFor="invite-code">
								Code from your authenticator app
							</label>
							<input
								id="invite-code"
								className="input w-full"
								autoComplete="one-time-code"
								value={code}
								onChange={(event) => setCode(event.target.value)}
							/>
						</div>
						{problem === null ? null : (
							<p role="alert" className="text-sm text-error">
								{problem}
							</p>
						)}
						<div className="flex flex-col gap-2 sm:flex-row">
							<button
								type="button"
								className="btn btn-primary flex-1"
								disabled={busy || password === "" || code === ""}
								onClick={acceptPassword}
							>
								Create account
							</button>
							<button
								type="button"
								className="btn btn-ghost"
								onClick={() => {
									setStage("choose");
									setSecret(null);
									setPassword("");
									setCode("");
									setProblem(null);
								}}
							>
								Start over
							</button>
						</div>
					</div>
				)}
			</div>
		</div>
	);
}
