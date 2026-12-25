/**
 * A new way into an account (32.4 invitations and 32.16 sign-in resets): a link's token lives
 * in the URL's fragment; the page reads it once, takes it out of the address bar, keeps it in
 * memory only, and never writes it (or any secret) to storage. A person chooses a passkey or a
 * password and authenticator app; recovery codes are shown only after the account is confirmed.
 */

import { useNavigate } from "@tanstack/react-router";
import { type ReactNode, useEffect, useRef, useState } from "react";
import { preferences } from "../stores/preferences";
import { session } from "../stores/session";
import { basePath } from "../workspace";
import { said } from "./api";
import { goOnAfter } from "./goOn";
import { QrCode } from "./QrCode";
import { RecoveryCodes } from "./RecoveryCodes";
import { usePeople } from "./store";
import { totpAddress } from "./totp";
import { createPasskey, passkeysSupported } from "./webauthn";

export interface HeldLink {
	token: string | null;
	accepted: boolean;
}

export interface NewSignInWords {
	loading: string;
	errorTitle: string;
	noToken: string;
	acceptPassword: string;
}

export interface PasswordAttempt {
	token: string;
	handle: string;
	displayName: string;
	password: string;
	code: string;
}

export interface NewSignInProps<T> {
	held: HeldLink;
	idPrefix: string;
	lookup: (token: string) => Promise<T>;
	words: NewSignInWords;
	heading: (info: T) => ReactNode;
	intro?: ReactNode;
	handle: boolean;
	totpUser: (info: T, handle: string) => string;
	beginPassword: (token: string) => Promise<string>;
	acceptPassword: (input: PasswordAttempt) => Promise<readonly string[]>;
	startPasskey: (
		token: string,
		handle: string,
		displayName: string,
	) => Promise<{ options: unknown }>;
	finishPasskey: (token: string, credential: unknown, name: string) => Promise<void>;
}

type Stage = "loading" | "choose" | "password" | "recovery" | "error";

export function NewSignIn<T>({
	held,
	idPrefix,
	lookup,
	words,
	heading,
	intro,
	handle: needsHandle,
	totpUser,
	beginPassword,
	acceptPassword,
	startPasskey,
	finishPasskey,
}: NewSignInProps<T>) {
	const navigate = useNavigate();
	const [stage, setStage] = useState<Stage>("loading");
	const [token, setToken] = useState<string | null>(null);
	const [info, setInfo] = useState<T | null>(null);
	const [problem, setProblem] = useState<string | null>(null);
	const [handle, setHandle] = useState("");
	const [displayName, setDisplayName] = useState("");
	const [secret, setSecret] = useState<string | null>(null);
	const [password, setPassword] = useState("");
	const [code, setCode] = useState("");
	const [codes, setCodes] = useState<readonly string[]>([]);
	const [busy, setBusy] = useState(false);
	const started = useRef(false);

	const finish = () => {
		held.accepted = true;
		usePeople.getState().resetViewer();
		preferences.getState().clear();
		session.setState({ state: "signed-in" });
		void goOnAfter(navigate, `${basePath()}/account`).then(() => {
			held.token = null;
			held.accepted = false;
		});
	};

	useEffect(() => {
		if (started.current) {
			return;
		}
		started.current = true;
		// (Leaving the page drops the token, except during the remount after signing in.)
		const leave = () => {
			if (!held.accepted) {
				held.token = null;
			}
		};
		const given = window.location.hash.replace(/^#/, "");
		if (given !== "") {
			held.token = given;
			held.accepted = false;
		}
		const givenToken = given !== "" ? given : held.token;
		// (The token is taken out of the address bar at once: no reload, history or copy leaks it.)
		window.history.replaceState(null, "", window.location.pathname + window.location.search);
		if (givenToken !== null && givenToken !== "" && held.accepted) {
			// (The page was remounted as the session became signed in: the link is used.)
			void goOnAfter(navigate, `${basePath()}/account`).then(() => {
				held.token = null;
				held.accepted = false;
			});
			return leave;
		}
		if (givenToken === null || givenToken === "") {
			setProblem(words.noToken);
			setStage("error");
			return leave;
		}
		setToken(givenToken);
		void lookup(givenToken)
			.then((found) => {
				setInfo(found);
				setStage("choose");
			})
			.catch((error: unknown) => {
				held.token = null;
				held.accepted = false;
				setProblem(said(error));
				setStage("error");
			});
		return leave;
	}, [held, lookup, navigate, words.noToken]);

	const begin = () => {
		if (token === null) {
			return;
		}
		if (needsHandle && handle.trim() === "") {
			setProblem("Enter a handle first.");
			return;
		}
		setBusy(true);
		setProblem(null);
		void beginPassword(token)
			.then((answer) => {
				setSecret(answer);
				setStage("password");
			})
			.catch((error: unknown) => setProblem(said(error)))
			.finally(() => setBusy(false));
	};

	const accept = () => {
		if (token === null) {
			return;
		}
		if (needsHandle && handle.trim() === "") {
			setProblem("Enter a handle first.");
			return;
		}
		setBusy(true);
		setProblem(null);
		void acceptPassword({
			token,
			handle: handle.trim(),
			displayName: displayName.trim() || handle.trim(),
			password,
			code,
		})
			.then((answer) => {
				// (The layout changes when the session becomes signed in; wait until the codes
				// are acknowledged, or the page would remount and lose them before they are read.)
				setCodes(answer);
				setStage("recovery");
			})
			.catch((error: unknown) => setProblem(said(error)))
			.finally(() => setBusy(false));
	};

	const passkey = () => {
		if (token === null) {
			return;
		}
		if (needsHandle && handle.trim() === "") {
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
			const started = await startPasskey(token, handle.trim(), displayName.trim() || handle.trim());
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
			await finishPasskey(token, result.credential, "Passkey");
			finish();
		})()
			.catch((error: unknown) => setProblem(said(error)))
			.finally(() => setBusy(false));
	};

	if (stage === "loading") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<output>{words.loading}</output>
			</div>
		);
	}

	if (stage === "error") {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-md bg-base-200 p-6 shadow">
					<h1 className="card-title text-xl">{words.errorTitle}</h1>
					{problem === null ? null : (
						<p role="alert" className="mt-3 text-error">
							{problem}
						</p>
					)}
				</div>
			</div>
		);
	}

	if (stage === "recovery") {
		return (
			<div className="mx-auto w-full max-w-2xl p-4">
				<h1 className="mb-4 text-2xl font-bold">You're in</h1>
				<RecoveryCodes codes={codes} onDone={finish} />
			</div>
		);
	}

	const user = info === null ? "" : totpUser(info, handle);

	return (
		<div className="mx-auto flex min-h-screen w-full max-w-2xl items-center justify-center p-4">
			<div className="card w-full bg-base-200 p-6 shadow">
				{info === null ? null : heading(info)}
				{intro}

				{stage === "choose" ? (
					<div className="mt-4 space-y-4">
						{needsHandle ? (
							<>
								<div>
									<label className="label" htmlFor={`${idPrefix}-handle`}>
										Handle
									</label>
									<input
										id={`${idPrefix}-handle`}
										className="input w-full"
										autoComplete="username"
										value={handle}
										onChange={(event) => setHandle(event.target.value)}
									/>
								</div>
								<div>
									<label className="label" htmlFor={`${idPrefix}-name`}>
										Name
									</label>
									<input
										id={`${idPrefix}-name`}
										className="input w-full"
										autoComplete="name"
										value={displayName}
										onChange={(event) => setDisplayName(event.target.value)}
									/>
								</div>
							</>
						) : null}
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
								onClick={passkey}
							>
								Use a passkey (recommended)
							</button>
							<button
								type="button"
								className="btn btn-outline flex-1"
								disabled={busy}
								onClick={begin}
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
						{needsHandle ? (
							<div>
								<label className="label" htmlFor={`${idPrefix}-handle`}>
									Handle
								</label>
								<input
									id={`${idPrefix}-handle`}
									className="input w-full"
									autoComplete="username"
									value={handle}
									onChange={(event) => setHandle(event.target.value)}
								/>
							</div>
						) : null}
						{secret === null || info === null ? null : (
							<div className="space-y-2">
								<p className="text-sm">
									Scan this QR code with your authenticator app, or enter the secret by hand.
								</p>
								{needsHandle && handle.trim() === "" ? (
									<p className="text-sm opacity-75">Enter your handle above to see your QR code.</p>
								) : (
									<div className="flex flex-col items-start gap-3 sm:flex-row">
										<QrCode
											text={totpAddress(user, secret)}
											label={`QR code for ${user}'s authenticator app`}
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
							<label className="label" htmlFor={`${idPrefix}-password`}>
								Password
							</label>
							<input
								id={`${idPrefix}-password`}
								className="input w-full"
								type="password"
								autoComplete="new-password"
								value={password}
								onChange={(event) => setPassword(event.target.value)}
							/>
							<p className="mt-1 text-xs opacity-60">At least 8 characters.</p>
						</div>
						<div>
							<label className="label" htmlFor={`${idPrefix}-code`}>
								Code from your authenticator app
							</label>
							<input
								id={`${idPrefix}-code`}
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
								onClick={accept}
							>
								{words.acceptPassword}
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
