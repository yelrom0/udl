/**
 * -----------------
 * - SignInLocks.tsx -
 * -----------------
 *
 * The sign-in locks a hub admin sees on the Hub page: the locked accounts and the locked
 * client addresses, each in its own list, with a button to unlock it.
 */

import { TimeAgo } from "@udl/ui";
import type { JsonObject, OperationViewProps } from "@udl/ui-sdk";
import { type Read, shape, some } from "@udl/ui-sdk/read";
import { useCallback, useEffect, useState } from "react";
import * as z from "zod/mini";
import { api } from "../api";
import { saidBy } from "../generated/run";

const LockedAccount = z.object({ user: z.string(), until: z.string() });
type LockedAccount = Readonly<Read<typeof LockedAccount>>;

const LockedAddress = z.object({ address: z.string(), until: z.string() });
type LockedAddress = Readonly<Read<typeof LockedAddress>>;

/** What `list_sign_in_locks` answers. A lock that isn't whole is left out. */
const Locks = shape({
	accounts: some(z.catch(z.nullable(LockedAccount), null)),
	addresses: some(z.catch(z.nullable(LockedAddress), null)),
});

export function SignInLocksView({ run }: OperationViewProps) {
	const [accounts, setAccounts] = useState<readonly LockedAccount[]>([]);
	const [addresses, setAddresses] = useState<readonly LockedAddress[]>([]);
	const [busy, setBusy] = useState<string | null>(null);
	const [problem, setProblem] = useState<{ message: string; hint: string | null } | null>(null);

	const load = useCallback(async () => {
		try {
			const locks = Locks.parse(await run({}));
			setAccounts(locks.accounts);
			setAddresses(locks.addresses);
			setProblem(null);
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
		<>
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
								<span className="text-xs opacity-70">
									<TimeAgo at={one.until} />
								</span>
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
								<span className="text-xs opacity-70">
									<TimeAgo at={one.until} />
								</span>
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
		</>
	);
}
