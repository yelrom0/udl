/** The signing key of a GitHub account: make, replace, remove, or only read it. */

import type { UdlApi } from "@udl/api";
import { useCallback, useEffect, useState } from "react";
import { ask } from "../stores/confirms";
import { saidBy } from "./run";

interface Key {
	readonly public_key: string | null;
	readonly made_at: string | null;
	readonly steps: readonly string[];
}

export interface SigningKeyProps {
	readonly account: string;
	readonly api: UdlApi;
	readonly canChange?: boolean;
}

/** The signing key part of a GitHub account's row, closed by default. */
export function SigningKey({ account, api, canChange = true }: SigningKeyProps) {
	const [key, setKey] = useState<Key | null>(null);
	const [said, setSaid] = useState<{ message: string; hint: string | null } | null>(null);

	const read = useCallback(async () => {
		try {
			const answered = await api.call("github_signing_key", { account });
			setKey({
				public_key: answered.public_key ?? null,
				made_at: answered.made_at ?? null,
				steps: answered.steps ?? [],
			});
		} catch (error) {
			setSaid(saidBy(error));
		}
	}, [account, api]);

	useEffect(() => {
		void read();
	}, [read]);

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
		try {
			await api.call("github_make_signing_key", { account, replace });
			setSaid(null);
			await read();
		} catch (error) {
			setSaid(saidBy(error));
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
		try {
			await api.call("github_remove_signing_key", { account });
			setSaid(null);
			await read();
		} catch (error) {
			setSaid(saidBy(error));
		}
	};

	const copy = async () => {
		if (key?.public_key) {
			await navigator.clipboard.writeText(key.public_key);
		}
	};

	return (
		<details className="collapse collapse-arrow border border-base-300">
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
				{key === null ? (
					<span className="loading loading-spinner loading-sm" />
				) : key.public_key === null ? (
					<>
						<p>udl can sign the commits its agents push, with a key that can do nothing else.</p>
						{canChange && (
							<button type="button" className="btn btn-sm" onClick={() => void make(false)}>
								Make a signing key
							</button>
						)}
					</>
				) : (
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
							{canChange && (
								<button type="button" className="btn btn-xs" onClick={() => void copy()}>
									Copy
								</button>
							)}
							{key.made_at !== null && (
								<span className="text-xs opacity-70">Made {key.made_at}</span>
							)}
						</div>
						<ol className="list-decimal pl-5 text-sm">
							{key.steps.map((step) => (
								<li key={step}>{step}</li>
							))}
						</ol>
						{canChange && (
							<div className="flex gap-2">
								<button type="button" className="btn btn-xs" onClick={() => void make(true)}>
									Replace
								</button>
								<button
									type="button"
									className="btn btn-xs btn-error"
									onClick={() => void remove()}
								>
									Remove
								</button>
							</div>
						)}
					</>
				)}
			</div>
		</details>
	);
}
