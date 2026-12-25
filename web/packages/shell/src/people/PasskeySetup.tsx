/**
 * --------------------
 * - PasskeySetup.tsx -
 * --------------------
 *
 * A hub admin sets up a security key for somebody else (57.9): the page says what the key
 * means before it starts, asks the browser for a cross-platform security key (so it doesn't
 * land in the admin's own password manager), and offers a reset link when the person is not
 * in the same place.
 */

import { useState } from "react";
import { api } from "../api";
import { runOperation, saidBy } from "../generated/run";
import { ConfirmationCancelled } from "../stores/confirmation";
import { registerPasskeyOptions, verifyPasskeyRegistration } from "./api";
import { usePeople } from "./store";
import { createPasskey, passkeysSupported } from "./webauthn";

interface Problem {
	readonly message: string;
	readonly hint: string | null;
}

export function PasskeySetup({ handle }: { readonly handle: string }) {
	const hubAdmin = usePeople((people) => people.hubAdmin);
	const [name, setName] = useState(`${handle}'s security key`);
	const [busy, setBusy] = useState(false);
	const [problem, setProblem] = useState<Problem | null>(null);
	const [notice, setNotice] = useState<string | null>(null);
	const [resetLink, setResetLink] = useState<string | null>(null);

	if (!hubAdmin) {
		return (
			<section className="flex flex-col gap-4">
				<h1 className="text-2xl font-semibold">Set up a security key</h1>
				<p>Only a hub admin can set up a security key for somebody else.</p>
			</section>
		);
	}

	const start = async () => {
		setProblem(null);
		setNotice(null);
		if (name.trim() === "") {
			setProblem({ message: "Give the security key a name.", hint: null });
			return;
		}
		if (!passkeysSupported()) {
			setProblem({ message: "This browser can't use security keys.", hint: null });
			return;
		}
		setBusy(true);
		try {
			const options = await registerPasskeyOptions(handle);
			const result = await createPasskey(options, { securityKey: true });
			if (result.kind === "cancelled") {
				setNotice("Setting up the security key was cancelled.");
				return;
			}
			if (result.kind === "unsupported") {
				setProblem({ message: "This browser can't use security keys.", hint: null });
				return;
			}
			await verifyPasskeyRegistration(handle, result.credential, name.trim());
			setNotice(`A security key is set up for ${handle}.`);
		} catch (error) {
			if (!(error instanceof ConfirmationCancelled)) {
				setProblem(saidBy(error));
			}
		} finally {
			setBusy(false);
		}
	};

	const reset = async () => {
		setProblem(null);
		setNotice(null);
		setBusy(true);
		try {
			const answer = (await runOperation(api, "reset_sign_in", { user: handle })) as {
				readonly link?: unknown;
			};
			if (typeof answer.link === "string") {
				setResetLink(answer.link);
			}
		} catch (error) {
			if (!(error instanceof ConfirmationCancelled)) {
				setProblem(saidBy(error));
			}
		} finally {
			setBusy(false);
		}
	};

	return (
		<section className="flex flex-col gap-4">
			<h1 className="text-2xl font-semibold">{`Set up a security key for ${handle}`}</h1>
			<ul className="list-disc pl-6 text-sm">
				<li>{`Whoever holds this key and knows its PIN can sign in as ${handle}.`}</li>
				<li>The key asks for a PIN, which has to be handed over too.</li>
				<li>If they aren't in the same place, a reset link is the better way.</li>
			</ul>
			<div className="card bg-base-200">
				<div className="card-body gap-3">
					<label className="label" htmlFor="security-key-name">
						<span className="label-text">What is this key called?</span>
					</label>
					<input
						id="security-key-name"
						className="input input-bordered"
						value={name}
						placeholder={`${handle}'s YubiKey`}
						onChange={(event) => setName(event.target.value)}
					/>
					<div className="card-actions items-center gap-2">
						<button
							type="button"
							className="btn btn-primary"
							disabled={busy}
							onClick={() => void start()}
						>
							Set up a security key
						</button>
						<button
							type="button"
							className="btn btn-ghost"
							disabled={busy}
							onClick={() => void reset()}
						>
							Make a reset link
						</button>
					</div>
					<p className="text-xs opacity-70">
						Opening a reset link ends all their sessions and removes their old ways to sign in.
					</p>
					{notice !== null && <output className="block text-sm">{notice}</output>}
					{problem !== null && (
						<div role="alert" className="alert alert-error">
							<span>
								{problem.message}
								{problem.hint !== null && (
									<span className="block text-xs opacity-80">{problem.hint}</span>
								)}
							</span>
						</div>
					)}
					{resetLink !== null && (
						<p className="text-sm break-all">
							Send this link to {handle}: <code>{resetLink}</code>
						</p>
					)}
				</div>
			</div>
		</section>
	);
}
