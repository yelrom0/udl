/**
 * Signing in (32.4): a hub asks for a handle, password and authenticator code (or a recovery
 * code), or a passkey; the hub's owner can still pair this browser or type the API key behind
 * "Sign in as the hub's owner". A standalone udl keeps the pairing page it always had.
 */

import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router";
import { textIfSent } from "@udl/ui-sdk/read";
import { useState } from "react";
import * as z from "zod/mini";
import { Logo } from "../components/Logo";
import { DeviceSignInPanel } from "../people/anotherDevice";
import { passkeySignInOptions, passkeySignInVerify, said, signInPerson } from "../people/api";
import { goOnAfter, goOnDestination } from "../people/goOn";
import { usePeople } from "../people/store";
import { getPasskey, passkeysSupported } from "../people/webauthn";
import { SignInError, session, signIn } from "../stores/session";

/** Where to go on to, and what to say first. */
const LoginSearch = z.object({
	next: textIfSent,
	notice: z.catch(z.optional(z.literal("passkey-removed")), undefined),
});

export const Route = createFileRoute("/login")({
	validateSearch: LoginSearch,
	beforeLoad: async ({ search }) => {
		// (A page already signed in has nothing to do here: it goes on to where it may read.)
		if (session.getState().state === "signed-in") {
			const destination = await goOnDestination(search.next);
			if (destination !== null) {
				throw redirect({ to: destination });
			}
		}
	},
	component: LoginPage,
});

function PairingHelp() {
	return (
		<div className="mt-4 space-y-1 text-sm">
			<p>
				On udl's machine, run <code>udl web open</code>.
			</p>
			<p>
				For another device, run <code>udl web pair</code> on udl's machine and open the link it
				prints on that device.
			</p>
		</div>
	);
}

function ApiKeyForm({ onDone }: { onDone: () => void | Promise<void> }) {
	const [key, setKey] = useState("");
	const [refused, setRefused] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	return (
		<form
			className="mt-4"
			onSubmit={(event) => {
				event.preventDefault();
				setBusy(true);
				setRefused(null);
				void signIn(key)
					.then(async () => {
						await usePeople.getState().identify();
						await onDone();
					})
					.catch((error: unknown) => {
						setRefused(error instanceof SignInError ? error.message : String(error));
					})
					.finally(() => setBusy(false));
			}}
		>
			<label className="label" htmlFor="api-key">
				API key
			</label>
			<input
				id="api-key"
				className="input w-full"
				type="password"
				autoComplete="current-password"
				value={key}
				onChange={(event) => setKey(event.target.value)}
			/>
			{refused === null ? null : (
				<p role="alert" className="mt-2 text-sm text-error">
					{refused}
				</p>
			)}
			<button type="submit" className="btn btn-primary mt-4 w-full" disabled={busy || key === ""}>
				Sign in
			</button>
			<p className="mt-2 text-xs opacity-60">It is `api.api_key` in the server's config.</p>
		</form>
	);
}

function StandaloneLogin({ next }: { next: string | undefined }) {
	const navigate = useNavigate();
	const [showKey, setShowKey] = useState(false);

	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
				<h1 className="card-title text-2xl">
					<Logo />
				</h1>
				<p className="opacity-70">This browser isn't paired with udl yet.</p>
				<PairingHelp />
				{showKey ? (
					<ApiKeyForm onDone={() => goOnAfter(navigate, next)} />
				) : (
					<button
						type="button"
						className="btn btn-sm btn-ghost mt-4"
						onClick={() => setShowKey(true)}
					>
						Use the API key instead
					</button>
				)}
			</div>
		</div>
	);
}

function HubLogin({ next, notice }: { next: string | undefined; notice: string | undefined }) {
	const navigate = useNavigate();
	const [ownerMode, setOwnerMode] = useState(false);
	const [deviceMode, setDeviceMode] = useState(false);
	const [handle, setHandle] = useState("");
	const [password, setPassword] = useState("");
	const [code, setCode] = useState("");
	const [refused, setRefused] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	const signInWithPassword = () => {
		setBusy(true);
		setRefused(null);
		void signInPerson(handle.trim(), password, code)
			.then(async () => {
				usePeople.getState().resetViewer();
				session.setState({ state: "signed-in" });
				await goOnAfter(navigate, next);
			})
			.catch((error: unknown) => {
				setRefused(said(error));
			})
			.finally(() => setBusy(false));
	};

	const signInWithPasskey = () => {
		if (!passkeysSupported()) {
			setRefused(
				"This browser can't use passkeys. Sign in with your password and authenticator code instead.",
			);
			return;
		}
		setBusy(true);
		setRefused(null);
		void (async () => {
			const options = await passkeySignInOptions(handle.trim());
			const result = await getPasskey(options);
			if (result.kind === "cancelled") {
				setRefused("Passkey sign-in was cancelled.");
				return;
			}
			if (result.kind === "unsupported") {
				setRefused(
					"This browser can't use passkeys. Sign in with your password and authenticator code instead.",
				);
				return;
			}
			await passkeySignInVerify(result.credential);
			usePeople.getState().resetViewer();
			session.setState({ state: "signed-in" });
			await goOnAfter(navigate, next);
		})()
			.catch((error: unknown) => {
				setRefused(said(error));
			})
			.finally(() => setBusy(false));
	};

	if (deviceMode) {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
					<h1 className="card-title text-2xl">
						<Logo />
					</h1>
					<h2 className="font-semibold">Sign in with another device</h2>
					<DeviceSignInPanel
						onSignedIn={async () => {
							usePeople.getState().resetViewer();
							session.setState({ state: "signed-in" });
							await goOnAfter(navigate, next);
						}}
						onCancel={() => setDeviceMode(false)}
					/>
				</div>
			</div>
		);
	}

	if (ownerMode) {
		return (
			<div className="flex min-h-screen items-center justify-center p-4">
				<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
					<h1 className="card-title text-2xl">
						<Logo />
					</h1>
					<p className="opacity-70">Sign in as the hub's owner.</p>
					<PairingHelp />
					<ApiKeyForm onDone={() => goOnAfter(navigate, next)} />
					<button
						type="button"
						className="btn btn-sm btn-ghost mt-2"
						onClick={() => setOwnerMode(false)}
					>
						Back to signing in
					</button>
				</div>
			</div>
		);
	}

	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
				<h1 className="card-title text-2xl">
					<Logo />
				</h1>
				<p className="opacity-70">Sign in to this hub.</p>
				{notice === "passkey-removed" ? (
					<output className="mt-2 block text-sm">
						You removed the passkey you were signed in with. Sign in another way.
					</output>
				) : null}
				<form
					className="mt-4 space-y-3"
					onSubmit={(event) => {
						event.preventDefault();
						signInWithPassword();
					}}
				>
					<div>
						<label className="label" htmlFor="sign-in-handle">
							Handle or email
						</label>
						<input
							id="sign-in-handle"
							className="input w-full"
							autoComplete="username"
							value={handle}
							onChange={(event) => setHandle(event.target.value)}
						/>
					</div>
					<div>
						<label className="label" htmlFor="sign-in-password">
							Password
						</label>
						<input
							id="sign-in-password"
							className="input w-full"
							type="password"
							autoComplete="current-password"
							value={password}
							onChange={(event) => setPassword(event.target.value)}
						/>
					</div>
					<div>
						<label className="label" htmlFor="sign-in-code">
							Code or recovery code
						</label>
						<input
							id="sign-in-code"
							className="input w-full"
							autoComplete="one-time-code"
							value={code}
							onChange={(event) => setCode(event.target.value)}
						/>
					</div>
					{refused === null ? null : (
						<p role="alert" className="text-sm text-error">
							{refused}
						</p>
					)}
					<button
						type="submit"
						className="btn btn-primary w-full"
						disabled={busy || handle.trim() === "" || password === "" || code === ""}
					>
						Sign in
					</button>
				</form>
				<div className="divider my-3 text-xs">or</div>
				<button
					type="button"
					className="btn btn-outline w-full"
					disabled={busy}
					onClick={signInWithPasskey}
				>
					Use a passkey
				</button>
				<button
					type="button"
					className="btn btn-outline mt-2 w-full"
					disabled={busy}
					onClick={() => setDeviceMode(true)}
				>
					Sign in with another device
				</button>
				{passkeysSupported() ? null : (
					<p className="mt-2 text-xs opacity-70">
						This browser can't use passkeys. Use your password and authenticator code instead.
					</p>
				)}
				<button
					type="button"
					className="btn btn-sm btn-ghost mt-4"
					onClick={() => setOwnerMode(true)}
				>
					Sign in as the hub's owner
				</button>
			</div>
		</div>
	);
}

function LoginPage() {
	const available = usePeople((people) => people.available);
	const methodsError = usePeople((people) => people.methodsError);
	const { next, notice } = Route.useSearch();
	if (available === true) {
		return <HubLogin next={next} notice={notice} />;
	}
	if (available === false) {
		return <StandaloneLogin next={next} />;
	}
	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
				<h1 className="card-title text-2xl">
					<Logo />
				</h1>
				{methodsError === null ? (
					<output className="mt-3">Checking how to sign in…</output>
				) : (
					<>
						<p role="alert" className="mt-3 text-error">
							{methodsError}
						</p>
						<button
							type="button"
							className="btn btn-primary mt-4"
							onClick={() => {
								void usePeople.getState().loadMethods();
							}}
						>
							Try again
						</button>
					</>
				)}
			</div>
		</div>
	);
}
