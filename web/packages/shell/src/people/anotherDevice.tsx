/**
 * Signing in with another device (57.11): a browser that is not signed in yet shows a code and
 * a QR code; a person already signed in on another device scans it or types the code, sees
 * which browser asks and from where, and approves or refuses. The code and the link are never
 * kept in the browser's storage, and the link's token is taken out of the address bar as soon
 * as the page reads it.
 */

import { Link, useNavigate } from "@tanstack/react-router";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { ConfirmHost } from "../components/ConfirmHost";
import { Logo } from "../components/Logo";
import { session, useSession } from "../stores/session";
import {
	answerDeviceSignIn,
	type DeviceSignInInspect,
	type DeviceSignInStart,
	deviceSignInStatus,
	inspectDeviceSignIn,
	said,
	startDeviceSignIn,
} from "./api";
import { QrCode } from "./QrCode";

/** How often the waiting browser asks whether it was approved. */
const POLL_MS = 2_000;

/**
 * The waiting browser's half: starts a sign-in, shows its code and QR code, and polls until a
 * signed-in person approves it or it stops. Nothing is kept once the panel is left.
 */
export function DeviceSignInPanel({
	onSignedIn,
	onCancel,
}: {
	readonly onSignedIn: () => void | Promise<void>;
	readonly onCancel?: () => void;
}) {
	const [attempt, setAttempt] = useState(0);
	const [started, setStarted] = useState<DeviceSignInStart | null>(null);
	const [problem, setProblem] = useState<string | null>(null);
	const onSignedInRef = useRef(onSignedIn);

	useEffect(() => {
		onSignedInRef.current = onSignedIn;
	});

	useEffect(() => {
		let cancelled = false;
		let timer: number | undefined;
		if (attempt > 0) {
			setStarted(null);
			setProblem(null);
		}
		const poll = () => {
			void deviceSignInStatus()
				.then((state) => {
					if (cancelled) {
						return;
					}
					if (state.state === "signed_in") {
						void onSignedInRef.current();
						return;
					}
					if (state.state === "refused") {
						setStarted(null);
						setProblem(state.message);
						return;
					}
					timer = window.setTimeout(poll, POLL_MS);
				})
				.catch((error: unknown) => {
					if (cancelled) {
						return;
					}
					setStarted(null);
					setProblem(said(error));
				});
		};
		void startDeviceSignIn()
			.then((one) => {
				if (cancelled) {
					return;
				}
				setStarted(one);
				poll();
			})
			.catch((error: unknown) => {
				if (cancelled) {
					return;
				}
				setProblem(said(error));
			});
		return () => {
			cancelled = true;
			if (timer !== undefined) {
				window.clearTimeout(timer);
			}
		};
	}, [attempt]);

	return (
		<div className="mt-4 space-y-3">
			{problem === null ? null : (
				<p role="alert" className="text-sm text-error">
					{problem}
				</p>
			)}
			{started === null ? (
				problem === null ? (
					<output className="block text-sm">Starting…</output>
				) : null
			) : (
				<>
					<p className="text-sm">
						On the device where you are already signed in, open Settings → Account → Sign in another
						device, or scan this QR code with its camera:
					</p>
					<div className="flex justify-center">
						<QrCode text={started.url} label="QR code to sign in with another device" />
					</div>
					<div className="text-center">
						<p className="text-xs opacity-70">Choose this number on the other device</p>
						<p className="text-4xl font-mono tracking-wider">{started.number}</p>
					</div>
					<div className="text-center">
						<p className="text-xs opacity-70">Or type this code there</p>
						<code className="break-all rounded-box bg-base-100 px-2 py-1 text-2xl font-mono tracking-wider">
							{started.code}
						</code>
					</div>
					<output className="block text-sm opacity-70">
						Waiting for approval on the other device…
					</output>
				</>
			)}
			{problem === null ? null : (
				<button
					type="button"
					className="btn btn-primary w-full"
					onClick={() => setAttempt((one) => one + 1)}
				>
					Try again
				</button>
			)}
			{onCancel === undefined ? null : (
				<div className="flex justify-center">
					<button type="button" className="btn btn-sm btn-ghost" onClick={onCancel}>
						Cancel
					</button>
				</div>
			)}
		</div>
	);
}

type Stage = "enter" | "checking" | "number" | "confirm" | "working" | "approved" | "refused";

type Lookup = { readonly link?: string; readonly code?: string };

/** The approving half: opened from the QR code's link (a link secret in the fragment) or by typing the code. */
export function AnotherDevicePage() {
	const navigate = useNavigate();
	const state = useSession();
	const [stage, setStage] = useState<Stage>("enter");
	const [lookup, setLookup] = useState<Lookup | null>(null);
	const [info, setInfo] = useState<DeviceSignInInspect | null>(null);
	const [code, setCode] = useState("");
	const [problem, setProblem] = useState<string | null>(null);
	const read = useRef(false);

	const inspect = useCallback((given: Lookup) => {
		setLookup(given);
		setProblem(null);
		setStage("checking");
		void inspectDeviceSignIn(given)
			.then((found) => {
				setInfo(found);
				setStage(found.numbers === null ? "confirm" : "number");
			})
			.catch((error: unknown) => {
				setProblem(said(error));
				setStage("enter");
			});
	}, []);

	useEffect(() => {
		if (read.current) {
			return;
		}
		read.current = true;
		const link = window.location.hash.replace(/^#/, "");
		if (link === "") {
			return;
		}
		// (The link secret is never sent to a server in an address or kept in the history.)
		window.history.replaceState(null, "", `${window.location.pathname}${window.location.search}`);
		if (session.getState().state === "signed-in") {
			inspect({ link });
		}
	}, [inspect]);

	const answer = (allow: boolean, number?: string) => {
		if (lookup === null) {
			return;
		}
		setProblem(null);
		setStage("working");
		void answerDeviceSignIn({ ...lookup, allow, ...(number === undefined ? {} : { number }) })
			.then((approved) => {
				setStage(approved ? "approved" : "refused");
			})
			.catch((error: unknown) => {
				setProblem(said(error));
				setStage("enter");
			});
	};

	if (state !== "signed-in") {
		return (
			<Frame>
				<p>Sign in to udl on this device first, then open the link again or enter the code.</p>
				<Link to="/login" className="btn btn-primary mt-4 w-full">
					Sign in
				</Link>
			</Frame>
		);
	}

	if (stage === "checking") {
		return (
			<Frame>
				<output className="mt-3 block">Checking the sign-in request…</output>
			</Frame>
		);
	}

	if (stage === "working") {
		return (
			<Frame>
				<output className="mt-3 block">Answering…</output>
			</Frame>
		);
	}

	if (stage === "approved") {
		return (
			<Frame>
				<p className="mt-3">
					{info === null ? "That browser is now signed in." : `${info.browser} is now signed in.`}
				</p>
				<button
					type="button"
					className="btn btn-primary mt-4 w-full"
					onClick={() => {
						void navigate({ to: "/" });
					}}
				>
					Done
				</button>
			</Frame>
		);
	}

	if (stage === "refused") {
		return (
			<Frame>
				<p className="mt-3">The sign-in was refused. Nothing was signed in.</p>
				<button
					type="button"
					className="btn btn-primary mt-4 w-full"
					onClick={() => {
						void navigate({ to: "/" });
					}}
				>
					Done
				</button>
			</Frame>
		);
	}

	if (stage === "number" && info !== null && info.numbers !== null) {
		return (
			<Frame>
				<p className="mt-3 text-sm">This browser wants to sign in:</p>
				<dl className="mt-2 space-y-1 text-sm">
					<div>
						<dt className="inline opacity-70">Browser: </dt>
						<dd className="inline">{info.browser}</dd>
					</div>
					<div>
						<dt className="inline opacity-70">From: </dt>
						<dd className="inline">{info.address}</dd>
					</div>
					<div>
						<dt className="inline opacity-70">Asked: </dt>
						<dd className="inline">{new Date(info.asked_at).toLocaleString()}</dd>
					</div>
				</dl>
				<p className="mt-3 text-sm font-medium">
					Go on only if you are signing in yourself right now. udl never sends you such a link.
				</p>
				<p className="mt-3 text-sm font-medium">Which number does the other device show?</p>
				{problem === null ? null : (
					<p role="alert" className="mt-2 text-sm text-error">
						{problem}
					</p>
				)}
				<div className="mt-3 grid grid-cols-3 gap-2">
					{info.numbers.map((number) => (
						<button
							key={number}
							type="button"
							className="btn btn-primary font-mono text-2xl"
							onClick={() => answer(true, number)}
						>
							{number}
						</button>
					))}
				</div>
				<button type="button" className="btn btn-outline mt-2 w-full" onClick={() => answer(false)}>
					It isn't me
				</button>
			</Frame>
		);
	}

	if (stage === "confirm" && info !== null) {
		return (
			<Frame>
				<p className="mt-3 text-sm">This browser wants to sign in:</p>
				<dl className="mt-2 space-y-1 text-sm">
					<div>
						<dt className="inline opacity-70">Browser: </dt>
						<dd className="inline">{info.browser}</dd>
					</div>
					<div>
						<dt className="inline opacity-70">From: </dt>
						<dd className="inline">{info.address}</dd>
					</div>
					<div>
						<dt className="inline opacity-70">Asked: </dt>
						<dd className="inline">{new Date(info.asked_at).toLocaleString()}</dd>
					</div>
				</dl>
				<p className="mt-3 text-sm opacity-75">
					Only approve if you started signing in on that device. Nobody from udl asks you for a
					code. You may be asked to confirm it's you.
				</p>
				{problem === null ? null : (
					<p role="alert" className="mt-2 text-sm text-error">
						{problem}
					</p>
				)}
				<div className="mt-4 space-y-2">
					<button type="button" className="btn btn-primary w-full" onClick={() => answer(true)}>
						Approve sign-in
					</button>
					<button type="button" className="btn btn-outline w-full" onClick={() => answer(false)}>
						It isn't me
					</button>
				</div>
			</Frame>
		);
	}

	return (
		<Frame>
			<p className="mt-3 text-sm">
				On the device that wants to sign in, find the code under Sign in with another device and
				type it here.
			</p>
			<form
				className="mt-4 space-y-3"
				onSubmit={(event) => {
					event.preventDefault();
					inspect({ code: code.trim() });
				}}
			>
				<div>
					<label className="label" htmlFor="device-sign-in-code">
						Code shown on the other device
					</label>
					<input
						id="device-sign-in-code"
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
				<button type="submit" className="btn btn-primary w-full" disabled={code.trim() === ""}>
					Continue
				</button>
			</form>
		</Frame>
	);
}

function Frame({ children }: { readonly children: ReactNode }) {
	return (
		<>
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
					<h1 className="card-title text-2xl">
						<Logo />
					</h1>
					<h2 className="font-semibold">Sign in with another device</h2>
					{children}
				</div>
			</div>
			<ConfirmHost />
		</>
	);
}
