/** The signing key of a GitHub account: make, replace, remove, or only read it. */

import type { UdlApi } from "@udl/api";
import { useState } from "react";
import { TimeAgo } from "../components/TimeAgo";
import { ConfirmationCancelled } from "../stores/confirmation";
import { ask } from "../stores/confirms";
import { confirming, saidBy } from "./run";

interface Key {
	readonly public_key: string | null;
	readonly made_at: string | null;
	readonly steps: readonly string[];
}

export interface SigningKeyProps {
	readonly account: string;
	readonly api: UdlApi;
}

/** The signing key part of a GitHub account's row, closed by default. */
export function SigningKey({ account, api }: SigningKeyProps) {
	const [key, setKey] = useState<Key | null>(null);
	const [loading, setLoading] = useState(false);
	const [busy, setBusy] = useState(false);
	const [said, setSaid] = useState<{ message: string; hint: string | null } | null>(null);
	const [copied, setCopied] = useState<string | null>(null);

	const read = async () => {
		setLoading(true);
		try {
			const answered = await api.call("github_signing_key", { account });
			setKey({
				public_key: answered.public_key ?? null,
				made_at: answered.made_at ?? null,
				steps: answered.steps ?? [],
			});
			setSaid(null);
		} catch (error) {
			setKey(null);
			setSaid(saidBy(error));
		} finally {
			setLoading(false);
		}
	};

	const make = async (replace: boolean) => {
		if (replace) {
			const yes = await ask(
				"Add the new key on GitHub before the next push. Commits GitHub has already verified stay verified.",
				{ ok: "Replace" },
			);
			if (!yes) {
				return;
			}
		}
		setBusy(true);
		try {
			await confirming(() => api.call("github_make_signing_key", { account, replace }));
			setSaid(null);
			await read();
		} catch (error) {
			if (error instanceof ConfirmationCancelled) {
				return;
			}
			setSaid(saidBy(error));
		} finally {
			setBusy(false);
		}
	};

	const remove = async () => {
		const yes = await ask(
			"udl pushes commits unsigned from now on. Commits GitHub has already verified stay verified.",
			{ ok: "Remove" },
		);
		if (!yes) {
			return;
		}
		setBusy(true);
		try {
			await confirming(() => api.call("github_remove_signing_key", { account }));
			setSaid(null);
			await read();
		} catch (error) {
			if (error instanceof ConfirmationCancelled) {
				return;
			}
			setSaid(saidBy(error));
		} finally {
			setBusy(false);
		}
	};

	const copy = async () => {
		const text = key?.public_key;
		if (!text) {
			return;
		}
		const byHand = "Select the field and copy it by hand.";
		if (navigator.clipboard?.writeText === undefined) {
			setCopied(byHand);
			return;
		}
		try {
			await navigator.clipboard.writeText(text);
			setCopied("Copied");
		} catch {
			setCopied(byHand);
		}
	};

	return (
		<details
			className="collapse collapse-arrow border border-base-300"
			onToggle={(event) => {
				if (event.currentTarget.open) {
					void read();
				}
			}}
		>
			<summary className="collapse-title cursor-pointer font-medium">Signing key</summary>
			<div className="collapse-content flex flex-col gap-3">
				{said !== null && (
					<div role="alert" className="alert alert-error">
						<span>
							{said.message}
							{said.hint !== null && <span className="block text-xs opacity-80">{said.hint}</span>}
						</span>
					</div>
				)}
				{loading && <span className="loading loading-spinner loading-sm" />}
				{!loading && key !== null && key.public_key === null && (
					<>
						<p>udl can sign the commits its agents push, with a key that can do nothing else.</p>
						<button
							type="button"
							className="btn btn-sm"
							disabled={busy}
							onClick={() => void make(false)}
						>
							Make a signing key
						</button>
					</>
				)}
				{!loading && key !== null && key.public_key !== null && (
					<>
						<label className="form-control">
							<span className="label-text">Public key</span>
							<input
								className="input input-bordered input-sm font-mono"
								readOnly
								value={key.public_key}
							/>
						</label>
						<div className="flex flex-wrap items-center gap-2">
							<button type="button" className="btn btn-xs" onClick={() => void copy()}>
								Copy
							</button>
							{copied !== null && <span className="text-xs opacity-70">{copied}</span>}
							{key.made_at !== null && (
								<span className="text-xs opacity-70">
									Made <TimeAgo at={key.made_at} />
								</span>
							)}
						</div>
						<ol className="list-decimal pl-5 text-sm">
							{key.steps.map((step) => (
								<li key={step}>{step}</li>
							))}
						</ol>
						<div className="flex gap-2">
							<button
								type="button"
								className="btn btn-xs"
								disabled={busy}
								onClick={() => void make(true)}
							>
								Replace
							</button>
							<button
								type="button"
								className="btn btn-xs btn-error"
								disabled={busy}
								onClick={() => void remove()}
							>
								Remove
							</button>
						</div>
					</>
				)}
			</div>
		</details>
	);
}
