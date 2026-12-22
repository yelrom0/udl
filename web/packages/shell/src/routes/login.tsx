/**
 * Signing in: this browser is paired with udl once, by a one-time link (`udl web open` on
 * udl's machine, or `udl web pair` there for another device), and the API key is still there
 * behind "Use the API key instead" for a script or a browser that cannot pair.
 */

import { createFileRoute, redirect, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import { SignInError, session, signIn } from "../stores/session";

export const Route = createFileRoute("/login")({
	beforeLoad: () => {
		// (A page already signed in has nothing to do here: the dashboard is where it goes.)
		if (session.getState().state === "signed-in") {
			throw redirect({ to: "/" });
		}
	},
	component: LoginPage,
});

function LoginPage() {
	const navigate = useNavigate();
	const [showKey, setShowKey] = useState(false);
	const [key, setKey] = useState("");
	const [refused, setRefused] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
				<h1 className="card-title text-2xl">udl</h1>
				<p className="opacity-70">This browser isn't paired with udl yet.</p>
				<div className="mt-4 space-y-1 text-sm">
					<p>
						On udl's machine, run <code>udl web open</code>.
					</p>
					<p>
						For another device, run <code>udl web pair</code> on udl's machine and open the link it
						prints on that device.
					</p>
				</div>
				{showKey ? (
					<form
						className="mt-4"
						onSubmit={(event) => {
							event.preventDefault();
							setBusy(true);
							setRefused(null);
							void signIn(key)
								.then(() => navigate({ to: "/" }))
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
						<button type="submit" className="btn btn-primary mt-4" disabled={busy || key === ""}>
							Sign in
						</button>
						<p className="mt-2 text-xs opacity-60">It is `api.api_key` in the server's config.</p>
					</form>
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
