/**
 * Pairing: `/ui/pair#<code>` signs a new browser in with a one-time code (from `udl web pair`
 * or `udl web open`), then goes to the dashboard. The code is in the URL's fragment: it never
 * reaches a server in a request line, only in the sign-in's body.
 */

import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { usePeople } from "../people/store";
import { preferences } from "../stores/preferences";
import { pair, SignInError } from "../stores/session";
import { landing } from "./login";

export const Route = createFileRoute("/pair")({
	component: PairPage,
});

function PairPage() {
	const navigate = useNavigate();
	const [refused, setRefused] = useState<string | null>(null);
	const started = useRef(false);

	useEffect(() => {
		if (started.current) {
			return;
		}
		started.current = true;
		const code = window.location.hash.replace(/^#/, "");
		if (code === "") {
			setRefused("This pairing link has no code.");
			return;
		}
		// (Take the code out of the address bar and history before redeeming it: it is a
		// secret, and a screenshot or a copied link should not carry it.)
		window.history.replaceState(null, "", window.location.pathname + window.location.search);
		void pair(code)
			.then(async () => {
				await usePeople.getState().identify();
				await preferences.getState().load();
				void navigate({ to: await landing() });
			})
			.catch((error: unknown) => {
				setRefused(error instanceof SignInError ? error.message : String(error));
			});
	}, [navigate]);

	return (
		<div className="flex min-h-screen items-center justify-center p-4">
			<div className="card w-full max-w-sm bg-base-200 p-6 shadow">
				<h1 className="card-title text-2xl">Pairing</h1>
				{refused === null ? (
					<p className="mt-2 opacity-70">Pairing this browser…</p>
				) : (
					<p role="alert" className="mt-2 text-sm text-error">
						{refused}
					</p>
				)}
			</div>
		</div>
	);
}
