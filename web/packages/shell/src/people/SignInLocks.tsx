/**
 * -----------------
 * - SignInLocks.tsx -
 * -----------------
 *
 * The sign-in locks an admin sees on the Members page: the locked accounts and the locked
 * client addresses, each in its own list, with a button to unlock it.
 */

import type { JsonObject, JsonValue, OperationViewProps } from "@udl/ui-sdk";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";
import { saidBy } from "../generated/run";

interface LockedAccount {
	readonly user: string;
	readonly until: string;
}

interface LockedAddress {
	readonly address: string;
	readonly until: string;
}

function isObject(value: JsonValue): value is JsonObject {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function accountsOf(value: JsonValue): readonly LockedAccount[] {
	if (!isObject(value) || !Array.isArray(value.accounts)) {
		return [];
	}
	const found: LockedAccount[] = [];
	for (const one of value.accounts) {
		if (isObject(one) && typeof one.user === "string" && typeof one.until === "string") {
			found.push({ user: one.user, until: one.until });
		}
	}
	return found;
}

function addressesOf(value: JsonValue): readonly LockedAddress[] {
	if (!isObject(value) || !Array.isArray(value.addresses)) {
		return [];
	}
	const found: LockedAddress[] = [];
	for (const one of value.addresses) {
		if (isObject(one) && typeof one.address === "string" && typeof one.until === "string") {
			found.push({ address: one.address, until: one.until });
		}
	}
	return found;
}

export function SignInLocksView({ run }: OperationViewProps) {
	const [accounts, setAccounts] = useState<readonly LockedAccount[]>([]);
	const [addresses, setAddresses] = useState<readonly LockedAddress[]>([]);
	const [busy, setBusy] = useState<string | null>(null);
	const [problem, setProblem] = useState<{ message: string; hint: string | null } | null>(null);

	const load = useCallback(async () => {
		try {
			const value = await run({});
			setAccounts(accountsOf(value));
			setAddresses(addressesOf(value));
		} catch (error) {
			setProblem(saidBy(error));
		}
	}, [run]);

	useEffect(() => {
		void load();
	}, [load]);

	const unlock = async (key: string, body: JsonObject) => {
		setBusy(key);
		setProblem(null);
		try {
			await api.callNamed("reset_sign_in_lock", body);
			await load();
		} catch (error) {
			setProblem(saidBy(error));
		} finally {
			setBusy(null);
		}
	};

	return (
		<article className="card bg-base-200">
			<div className="card-body">
				<h4 className="card-title">Sign-in locks</h4>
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
				<section aria-label="Locked accounts">
					<h5 className="font-semibold">Locked accounts</h5>
					{accounts.length === 0 ? (
						<p className="text-sm opacity-70">No account is locked.</p>
					) : (
						<ul className="flex flex-col gap-2">
							{accounts.map((one) => (
								<li key={one.user} className="flex items-center gap-2">
									<span className="font-mono">{one.user}</span>
									<span className="text-xs opacity-70">until {one.until}</span>
									<button
										type="button"
										className="btn btn-primary btn-xs"
										disabled={busy !== null}
										onClick={() => void unlock(`user:${one.user}`, { user: one.user })}
									>
										{`Unlock ${one.user}`}
									</button>
								</li>
							))}
						</ul>
					)}
				</section>
				<section aria-label="Locked addresses">
					<h5 className="font-semibold">Locked addresses</h5>
					{addresses.length === 0 ? (
						<p className="text-sm opacity-70">No address is locked.</p>
					) : (
						<ul className="flex flex-col gap-2">
							{addresses.map((one) => (
								<li key={one.address} className="flex items-center gap-2">
									<span className="font-mono">{one.address}</span>
									<span className="text-xs opacity-70">until {one.until}</span>
									<button
										type="button"
										className="btn btn-primary btn-xs"
										disabled={busy !== null}
										onClick={() => void unlock(`address:${one.address}`, { address: one.address })}
									>
										{`Unlock ${one.address}`}
									</button>
								</li>
							))}
						</ul>
					)}
				</section>
			</div>
		</article>
	);
}
