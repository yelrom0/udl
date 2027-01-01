/**
 * A person's own account page (32.4): their name, memberships, passkeys, password, second
 * factor, sessions and personal tokens. A hub's API key and a standalone udl get a plain
 * sentence here instead; every refusal is shown in the server's own words.
 */

import { createFileRoute, useLocation, useNavigate } from "@tanstack/react-router";
import { type ReactNode, useCallback, useEffect, useRef, useState } from "react";
import { StartPageSelect } from "../components/StartPageSelect";
import { TypingSelect } from "../components/TypingSelect";
import {
	type Account,
	type AISetupInfo,
	changePassword,
	confirmAddPassword,
	confirmTotp,
	createToken,
	endOtherSessions,
	getAccount,
	getOAuthGrants,
	type OAuthGrantInfo,
	PeopleError,
	registerPasskeyOptions,
	removePasskey,
	renamePasskey,
	revokeOAuthGrant,
	revokeSession,
	revokeToken,
	said,
	startAddPassword,
	startTotpSetup,
	verifyPasskeyRegistration,
} from "../people/api";
import { visiblePages } from "../people/nav";
import {
	ACCOUNT_CARDS,
	NEWS_HINT,
	NEWS_TITLE,
	newsBy,
	newsRemedy,
	newsSentence,
	newsWords,
} from "../people/notices";
import { scopesInWords } from "../people/oauth";
import { QrCode } from "../people/QrCode";
import { RecoveryCodes } from "../people/RecoveryCodes";
import { usePeople } from "../people/store";
import { tokenExpiresAt, tokenMaxDate, tokenMinDate } from "../people/tokenDates";
import { totpAddress } from "../people/totp";
import { createPasskey, passkeysSupported } from "../people/webauthn";
import { useChanges } from "../plugins/changes";
import { ask } from "../stores/confirms";
import { useNav } from "../stores/plugins";
import { preferences } from "../stores/preferences";
import { session } from "../stores/session";
import { basePath } from "../workspace";

export const Route = createFileRoute("/account")({
	component: AccountPage,
});

function when(iso: string): string {
	const date = new Date(iso);
	return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

function whenDate(iso: string): string {
	const date = new Date(iso);
	return Number.isNaN(date.getTime()) ? iso : date.toLocaleDateString();
}

/** The cards an address can name after its `#` (45.46). */
type CardAddress = (typeof ACCOUNT_CARDS)[keyof typeof ACCOUNT_CARDS];

function isCardAddress(hash: string): hash is CardAddress {
	return Object.values<string>(ACCOUNT_CARDS).includes(hash);
}

/** Go to the card that the page's address names, once it is there, and again for each link. */
function useNamedCard(ready: boolean): void {
	const location = useLocation();
	useEffect(() => {
		if (!ready || !isCardAddress(location.hash)) {
			return;
		}
		const card = document.getElementById(location.hash);
		card?.scrollIntoView();
		card?.querySelector("h2")?.focus({ preventScroll: true });
	}, [ready, location]);
}

function Card({
	title,
	address,
	children,
}: {
	title: string;
	/** What an address names it by; its heading can then have the focus. */
	address?: CardAddress;
	children: ReactNode;
}) {
	return (
		<section id={address} className="card border border-base-300 bg-base-100">
			<div className="card-body gap-3">
				<h2 className="card-title text-lg" tabIndex={address === undefined ? undefined : -1}>
					{title}
				</h2>
				{children}
			</div>
		</section>
	);
}

function PlainMessage({ title, children }: { title: string; children: ReactNode }) {
	return (
		<div className="mx-auto w-full max-w-2xl p-4">
			<h1 className="mb-3 text-2xl font-bold">{title}</h1>
			<div className="card border border-base-300 bg-base-100">
				<div className="card-body">
					<p>{children}</p>
				</div>
			</div>
		</div>
	);
}

function AccountPage() {
	const navigate = useNavigate();
	const available = usePeople((people) => people.available);
	const oauthAvailable = usePeople((people) => people.oauthAvailable);
	const viewer = usePeople((people) => people.viewer);
	const reads = usePeople((people) => people.reads);
	const manages = usePeople((people) => people.manages);
	const hubAdmin = usePeople((people) => people.hubAdmin);
	const navPages = useNav();
	const shownPages = visiblePages(navPages, reads, hubAdmin, viewer === "person", manages);
	const [account, setAccount] = useState<Account | null>(null);
	const [grants, setGrants] = useState<OAuthGrantInfo[]>([]);
	const [grantsLoaded, setGrantsLoaded] = useState(false);
	const [grantsProblem, setGrantsProblem] = useState<string | null>(null);
	const [loading, setLoading] = useState(true);
	const [problem, setProblem] = useState<string | null>(null);
	const [readProblem, setReadProblem] = useState<string | null>(null);
	const [notice, setNotice] = useState<string | null>(null);

	const loadGrants = useCallback(async () => {
		if (oauthAvailable === false) {
			setGrants([]);
			setGrantsLoaded(true);
			setGrantsProblem(null);
			return;
		}
		try {
			const connected = await getOAuthGrants();
			setGrants(connected);
			setGrantsLoaded(true);
			setGrantsProblem(null);
		} catch (error) {
			setGrantsProblem(said(error));
		}
	}, [oauthAvailable]);

	const reload = useCallback(async () => {
		const loadAccount = getAccount()
			.then((fresh) => {
				setAccount(fresh);
				setReadProblem(null);
			})
			.catch((error: unknown) => {
				if (
					error instanceof PeopleError &&
					error.status === 401 &&
					usePeople.getState().viewer === "person"
				) {
					usePeople.getState().resetViewer();
					preferences.getState().clear();
					session.setState({ state: "signed-out" });
					return;
				}
				setReadProblem(said(error));
			});
		await Promise.all([loadAccount, loadGrants()]);
	}, [loadGrants]);

	useChanges(
		["person_preference", "person_session", "oauth_grant", "access_token", "user", "membership"],
		() => {
			void reload();
		},
	);

	useEffect(() => {
		if (viewer !== "person") {
			setLoading(false);
			return;
		}
		setLoading(true);
		void reload().finally(() => setLoading(false));
	}, [viewer, reload]);

	useNamedCard(account !== null);

	if (available === false) {
		return (
			<PlainMessage title="Account">
				This udl isn't a hub, so there is no account page here.
			</PlainMessage>
		);
	}

	if (viewer === "key") {
		return (
			<PlainMessage title="Account">
				You're signed in with this hub's API key. Sign in as a person to manage an account.
			</PlainMessage>
		);
	}

	if (account === null) {
		if (loading) {
			return (
				<div className="mx-auto w-full max-w-3xl p-4">
					<output>Loading your account…</output>
				</div>
			);
		}
		return (
			<div className="mx-auto w-full max-w-3xl p-4">
				<h1 className="mb-3 text-2xl font-bold">Account</h1>
				<div role="alert" className="alert alert-error">
					<span>{readProblem ?? "Your account could not be read."}</span>
				</div>
				<button
					type="button"
					className="btn btn-primary mt-3"
					onClick={() => {
						setLoading(true);
						void reload().finally(() => setLoading(false));
					}}
				>
					Try again
				</button>
			</div>
		);
	}

	return (
		<div className="mx-auto w-full max-w-3xl min-w-0 space-y-4 p-4">
			<h1 className="text-2xl font-bold">Account</h1>
			{readProblem === null ? null : (
				<p role="alert" className="alert alert-error text-sm">
					{readProblem}
				</p>
			)}
			{problem === null ? null : (
				<p role="alert" className="alert alert-error text-sm">
					{problem}
				</p>
			)}
			{notice === null ? null : <output className="alert alert-success text-sm">{notice}</output>}
			<NoticesSection />
			<Card title="Start page">
				<StartPageSelect pages={shownPages} />
			</Card>
			<Card title="Typing">
				<TypingSelect />
			</Card>
			<Card title="You">
				<p className="text-lg font-semibold break-words">
					{account.user.display_name || account.user.handle}{" "}
					<span className="font-normal opacity-70">@{account.user.handle}</span>
				</p>
				{account.user.email === null ? null : (
					<p className="text-sm break-all opacity-80">{account.user.email}</p>
				)}
				<div className="text-sm">
					<p className="opacity-70">Workspaces</p>
					{account.memberships.length === 0 ? (
						<p>No workspaces yet.</p>
					) : (
						<ul className="mt-1 flex flex-wrap gap-2">
							{account.memberships.map((membership) => (
								<li key={membership.workspace} className="badge badge-outline">
									{membership.workspace} — {membership.role}
								</li>
							))}
						</ul>
					)}
				</div>
			</Card>
			<PasskeysSection
				account={account}
				reload={reload}
				onProblem={setProblem}
				onNotice={setNotice}
				navigate={navigate}
			/>
			<PasswordSection
				account={account}
				reload={reload}
				onProblem={setProblem}
				onNotice={setNotice}
			/>
			{account.has_password ? (
				<SecondFactorSection
					account={account}
					reload={reload}
					onProblem={setProblem}
					onNotice={setNotice}
				/>
			) : null}
			<SessionsSection
				account={account}
				reload={reload}
				onProblem={setProblem}
				onNotice={setNotice}
				navigate={navigate}
			/>
			{oauthAvailable !== false ? (
				<ConnectedProgramsSection
					grants={grants}
					problem={grantsProblem}
					reload={reload}
					onProblem={setProblem}
					onNotice={setNotice}
				/>
			) : null}
			<AISetupSection
				setup={account.ai_setup}
				grants={grants}
				grantsLoaded={grantsLoaded}
				reloadGrants={loadGrants}
			/>
			<TokensSection
				account={account}
				reload={reload}
				onProblem={setProblem}
				onNotice={setNotice}
			/>
		</div>
	);
}

function PasskeysSection({
	account,
	reload,
	onProblem,
	onNotice,
	navigate,
}: {
	account: Account;
	reload: () => Promise<void>;
	onProblem: (text: string | null) => void;
	onNotice: (text: string | null) => void;
	navigate: ReturnType<typeof useNavigate>;
}) {
	const [name, setName] = useState("Passkey");
	const [busy, setBusy] = useState<string | null>(null);
	const [renaming, setRenaming] = useState<{ id: string; value: string } | null>(null);
	const renameButtons = useRef<Record<string, HTMLButtonElement | null>>({});
	const renameInputs = useRef<Record<string, HTMLInputElement | null>>({});
	const onlyWayIn = account.passkeys.length === 1 && !account.has_password;

	const leaveRename = (credentialId: string): void => {
		setRenaming(null);
		requestAnimationFrame(() => {
			renameButtons.current[credentialId]?.focus();
		});
	};

	const saveRename = (credentialId: string): void => {
		const given = (renaming?.value ?? "").trim();
		if (given === "") {
			onProblem("Enter a name for the passkey.");
			return;
		}
		setBusy(`rename:${credentialId}`);
		onProblem(null);
		onNotice(null);
		void (async () => {
			let renamed = false;
			try {
				await renamePasskey(credentialId, given);
				renamed = true;
				setRenaming(null);
				await reload();
				onNotice("Passkey renamed.");
			} catch (error) {
				onProblem(said(error));
			} finally {
				setBusy(null);
				requestAnimationFrame(() => {
					if (renamed) {
						renameButtons.current[credentialId]?.focus();
					} else {
						renameInputs.current[credentialId]?.focus();
					}
				});
			}
		})();
	};

	const add = () => {
		if (!passkeysSupported()) {
			onProblem("This browser can't use passkeys.");
			return;
		}
		const given = name.trim();
		if (given === "") {
			onProblem("Enter a name for the passkey.");
			return;
		}
		setBusy("add");
		onProblem(null);
		onNotice(null);
		void (async () => {
			const options = await registerPasskeyOptions(account.user.handle);
			const result = await createPasskey(options);
			if (result.kind === "cancelled") {
				onNotice("Adding a passkey was cancelled.");
				return;
			}
			if (result.kind === "unsupported") {
				onProblem("This browser can't use passkeys.");
				return;
			}
			await verifyPasskeyRegistration(account.user.handle, result.credential, given);
			await reload();
			onNotice("Passkey added.");
		})()
			.catch((error: unknown) => onProblem(said(error)))
			.finally(() => setBusy(null));
	};

	const remove = (credentialId: string, passkeyName: string) => {
		const signsOut = account.signed_in_with === `passkey:${credentialId}`;
		const question = signsOut
			? `Remove the passkey "${passkeyName}"? You won't be able to sign in with it again, and removing it signs you out of this browser.`
			: `Remove the passkey "${passkeyName}"? You won't be able to sign in with it again.`;
		void ask(question, {
			ok: "Remove passkey",
		}).then(async (yes) => {
			if (!yes) {
				return;
			}
			setBusy(`remove:${credentialId}`);
			onProblem(null);
			onNotice(null);
			try {
				const signedOut = await removePasskey(credentialId);
				if (signedOut) {
					usePeople.getState().resetViewer();
					preferences.getState().clear();
					session.setState({ state: "signed-out" });
					void navigate({ to: "/login", search: { notice: "passkey-removed" } });
					return;
				}
				await reload();
				onNotice("Passkey removed.");
			} catch (error) {
				onProblem(said(error));
			} finally {
				setBusy(null);
			}
		});
	};

	return (
		<Card title="Passkeys">
			{account.passkeys.length === 0 ? (
				<p className="text-sm opacity-75">No passkeys yet.</p>
			) : (
				<ul className="space-y-2">
					{account.passkeys.map((passkey) => (
						<li
							key={passkey.id}
							className="flex min-w-0 flex-col gap-2 rounded-box bg-base-200 p-3 sm:flex-row sm:items-center sm:justify-between"
						>
							<div className="min-w-0 flex-1">
								{renaming?.id === passkey.credential_id ? (
									<div className="flex flex-col gap-2 sm:flex-row sm:items-center">
										<input
											ref={(node) => {
												renameInputs.current[passkey.credential_id] = node;
											}}
											aria-label={`New name for ${passkey.name}`}
											className="input input-sm w-full"
											maxLength={100}
											onChange={(event) =>
												setRenaming({ id: passkey.credential_id, value: event.target.value })
											}
											onKeyDown={(event) => {
												if (event.key === "Enter") {
													event.preventDefault();
													saveRename(passkey.credential_id);
												}
												if (event.key === "Escape") {
													event.preventDefault();
													leaveRename(passkey.credential_id);
												}
											}}
											value={renaming.value}
										/>
										<div className="flex gap-2">
											<button
												type="button"
												className="btn btn-sm btn-primary"
												disabled={busy !== null}
												onClick={() => saveRename(passkey.credential_id)}
											>
												Save
											</button>
											<button
												type="button"
												className="btn btn-sm btn-outline"
												disabled={busy !== null}
												onClick={() => leaveRename(passkey.credential_id)}
											>
												Cancel
											</button>
										</div>
									</div>
								) : (
									<>
										<p className="font-medium break-words">{passkey.name}</p>
										<p className="text-xs opacity-70">
											Added {whenDate(passkey.created_at)}
											{passkey.last_used_at === null
												? " · never used"
												: ` · last used ${whenDate(passkey.last_used_at)}`}
										</p>
									</>
								)}
							</div>
							{renaming?.id === passkey.credential_id ? null : (
								<div className="flex gap-2 self-start sm:self-auto">
									<button
										type="button"
										className="btn btn-sm btn-outline"
										disabled={busy !== null}
										aria-label={`Rename ${passkey.name}`}
										onClick={() => {
											setRenaming({ id: passkey.credential_id, value: passkey.name });
											requestAnimationFrame(() => {
												renameInputs.current[passkey.credential_id]?.focus();
											});
										}}
										ref={(node) => {
											renameButtons.current[passkey.credential_id] = node;
										}}
									>
										Rename
									</button>
									<button
										type="button"
										className="btn btn-sm btn-outline"
										disabled={busy !== null || onlyWayIn}
										aria-label={`Remove passkey ${passkey.name}`}
										onClick={() => remove(passkey.credential_id, passkey.name)}
									>
										Remove passkey
									</button>
								</div>
							)}
						</li>
					))}
				</ul>
			)}
			{onlyWayIn ? (
				<p className="text-xs opacity-70">
					This is your only way in, so it can't be removed. Add another passkey or a password first.
				</p>
			) : null}
			<p className="text-xs opacity-70">
				A passkey's name is kept in udl only: it doesn't change the name in your password manager or
				on the device.
			</p>
			<div className="flex flex-col gap-2 sm:flex-row sm:items-end">
				<div className="min-w-0 flex-1">
					<label className="label" htmlFor="account-passkey-name">
						Passkey name
					</label>
					<input
						id="account-passkey-name"
						className="input w-full"
						maxLength={100}
						value={name}
						onChange={(event) => setName(event.target.value)}
					/>
				</div>
				<button type="button" className="btn btn-primary" disabled={busy !== null} onClick={add}>
					Add a passkey
				</button>
			</div>
		</Card>
	);
}

function NoticesSection() {
	const viewer = usePeople((people) => people.viewer);
	const notices = usePeople((people) => people.notices);
	const notRead = usePeople((people) => people.noticesProblem);
	const loadNotices = usePeople((people) => people.loadNotices);
	const markNoticesSeen = usePeople((people) => people.markNoticesSeen);
	const [notMarked, setNotMarked] = useState<string | null>(null);
	const [notice, setNotice] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const problem = notMarked ?? notRead;

	useEffect(() => {
		if (viewer === "person") {
			void loadNotices();
		}
	}, [viewer, loadNotices]);

	const markRead = () => {
		setBusy(true);
		setNotMarked(null);
		setNotice(null);
		void markNoticesSeen()
			.then((marked) =>
				setNotice(marked === 1 ? "1 entry marked as read." : `${marked} entries marked as read.`),
			)
			.catch((error: unknown) => setNotMarked(said(error)))
			.finally(() => setBusy(false));
	};

	return (
		<Card title={NEWS_TITLE} address={ACCOUNT_CARDS.news}>
			<p className="text-sm opacity-75">{NEWS_HINT}</p>
			{problem === null ? null : (
				<p role="alert" className="alert alert-error text-sm">
					{problem}
				</p>
			)}
			{notice === null ? null : <output className="alert alert-success text-sm">{notice}</output>}
			{notices === null ? (
				problem === null ? (
					<output className="text-sm opacity-75">Loading the news…</output>
				) : (
					<button type="button" className="btn btn-sm" onClick={() => void loadNotices()}>
						Try again
					</button>
				)
			) : notices.length === 0 ? (
				<p className="text-sm opacity-75">No news yet.</p>
			) : (
				<>
					<ul className="space-y-2" aria-label={NEWS_TITLE}>
						{notices.map((one) => {
							const remedy = newsRemedy(one);
							return (
								<li
									key={one.id}
									className="rounded-box bg-base-200 p-3 text-sm"
									aria-label={newsSentence(one, whenDate(one.at))}
								>
									<p className="font-medium break-words">{newsWords(one)}</p>
									<p className="text-xs opacity-70">
										{newsBy(one)} · {whenDate(one.at)}
										{one.seen ? "" : " · unread"}
									</p>
									{remedy === null ? null : (
										<a className="link text-xs" href={remedy.href}>
											Not you? {remedy.to}
										</a>
									)}
								</li>
							);
						})}
					</ul>
					{notices.every((one) => one.seen) ? null : (
						<button
							type="button"
							className="btn btn-sm btn-primary self-start"
							disabled={busy}
							onClick={markRead}
						>
							Mark as read
						</button>
					)}
				</>
			)}
		</Card>
	);
}

function PasswordSection({
	account,
	reload,
	onProblem,
	onNotice,
}: {
	account: Account;
	reload: () => Promise<void>;
	onProblem: (text: string | null) => void;
	onNotice: (text: string | null) => void;
}) {
	const [next, setNext] = useState("");
	const [busy, setBusy] = useState(false);
	const [pending, setPending] = useState<{ secret: string } | null>(null);
	const [password, setPassword] = useState("");
	const [code, setCode] = useState("");
	const [newCodes, setNewCodes] = useState<readonly string[] | null>(null);

	const start = () => {
		setBusy(true);
		onProblem(null);
		onNotice(null);
		setNewCodes(null);
		void startAddPassword()
			.then((answer) => {
				setPending(answer);
				setPassword("");
				setCode("");
			})
			.catch((error: unknown) => onProblem(said(error)))
			.finally(() => setBusy(false));
	};

	const confirmAdd = () => {
		if (pending === null) {
			return;
		}
		if (password.length < 8) {
			onProblem("Use at least 8 characters for the password.");
			return;
		}
		if (code.trim() === "") {
			onProblem("Enter the code from your authenticator app.");
			return;
		}
		setBusy(true);
		onProblem(null);
		onNotice(null);
		void confirmAddPassword(password, code)
			.then(async (codes) => {
				setNewCodes(codes);
				setPending(null);
				setPassword("");
				setCode("");
				await reload();
				onNotice("Password added.");
			})
			.catch((error: unknown) => onProblem(said(error)))
			.finally(() => setBusy(false));
	};

	if (!account.has_password) {
		return (
			<Card title="Password" address={ACCOUNT_CARDS.password}>
				{newCodes === null ? null : (
					<RecoveryCodes codes={newCodes} onDone={() => setNewCodes(null)} />
				)}
				<p className="text-sm">This account has no password. Sign in with your passkey.</p>
				{account.passkeys.length === 0 ? null : pending === null ? (
					<button
						type="button"
						className="btn btn-primary self-start"
						disabled={busy}
						onClick={start}
					>
						Add a password
					</button>
				) : (
					<div className="space-y-3">
						<div className="flex flex-col items-start gap-3 sm:flex-row">
							<QrCode
								text={totpAddress(account.user.handle, pending.secret)}
								label={`QR code for ${account.user.handle}'s authenticator app`}
							/>
							<div className="min-w-0">
								<p className="text-xs opacity-70">Secret</p>
								<code className="break-all rounded-box bg-base-200 px-2 py-1 text-sm">
									{pending.secret}
								</code>
							</div>
						</div>
						<p className="text-sm opacity-80">
							Scan the QR code with your authenticator app, choose a password, then enter the first
							code it shows. Nothing changes until the code is right.
						</p>
						<div>
							<label className="label" htmlFor="account-add-password">
								Password
							</label>
							<input
								id="account-add-password"
								className="input w-full"
								type="password"
								autoComplete="new-password"
								value={password}
								onChange={(event) => setPassword(event.target.value)}
							/>
							<p className="mt-1 text-xs opacity-60">At least 8 characters.</p>
						</div>
						<div>
							<label className="label" htmlFor="account-add-password-code">
								Code from your authenticator app
							</label>
							<input
								id="account-add-password-code"
								className="input w-full"
								autoComplete="one-time-code"
								value={code}
								onChange={(event) => setCode(event.target.value)}
							/>
						</div>
						<div className="flex flex-col gap-2 sm:flex-row">
							<button
								type="button"
								className="btn btn-primary"
								disabled={busy}
								onClick={confirmAdd}
							>
								Add password
							</button>
							<button
								type="button"
								className="btn btn-ghost"
								onClick={() => {
									setPending(null);
									setPassword("");
									setCode("");
								}}
							>
								Cancel
							</button>
						</div>
					</div>
				)}
			</Card>
		);
	}

	const submit = () => {
		if (next === "") {
			onProblem("Enter a new password.");
			return;
		}
		setBusy(true);
		onProblem(null);
		onNotice(null);
		void changePassword(next)
			.then(async (ended) => {
				setNext("");
				await reload();
				onNotice(
					ended === 1
						? "Password changed. 1 other session ended."
						: `Password changed. ${ended} other sessions ended.`,
				);
			})
			.catch((error: unknown) => onProblem(said(error)))
			.finally(() => setBusy(false));
	};

	return (
		<Card title="Password" address={ACCOUNT_CARDS.password}>
			{newCodes === null ? null : (
				<RecoveryCodes codes={newCodes} onDone={() => setNewCodes(null)} />
			)}
			<form
				className="space-y-3"
				onSubmit={(event) => {
					event.preventDefault();
					submit();
				}}
			>
				<div>
					<label className="label" htmlFor="account-new-password">
						New password
					</label>
					<input
						id="account-new-password"
						className="input w-full"
						type="password"
						autoComplete="new-password"
						value={next}
						onChange={(event) => setNext(event.target.value)}
					/>
				</div>
				<p className="text-xs opacity-70">Changing your password signs out your other sessions.</p>
				<button type="submit" className="btn btn-primary" disabled={busy}>
					Change password
				</button>
			</form>
		</Card>
	);
}

function SecondFactorSection({
	account,
	reload,
	onProblem,
	onNotice,
}: {
	account: Account;
	reload: () => Promise<void>;
	onProblem: (text: string | null) => void;
	onNotice: (text: string | null) => void;
}) {
	const [pending, setPending] = useState<{
		secret: string;
		recovery_codes: readonly string[];
	} | null>(null);
	const [newCode, setNewCode] = useState("");
	const [newCodes, setNewCodes] = useState<readonly string[] | null>(null);
	const [busy, setBusy] = useState(false);

	const start = () => {
		setBusy(true);
		onProblem(null);
		onNotice(null);
		setNewCodes(null);
		void startTotpSetup()
			.then((answer) => {
				setPending(answer);
				setNewCode("");
			})
			.catch((error: unknown) => onProblem(said(error)))
			.finally(() => setBusy(false));
	};

	const confirm = () => {
		if (pending === null) {
			return;
		}
		setBusy(true);
		onProblem(null);
		onNotice(null);
		void confirmTotp(newCode)
			.then(async () => {
				setNewCodes(pending.recovery_codes);
				setPending(null);
				setNewCode("");
				await reload();
				onNotice("Second factor confirmed.");
			})
			.catch((error: unknown) => onProblem(said(error)))
			.finally(() => setBusy(false));
	};

	return (
		<Card title="Second factor">
			<p className="text-sm">
				{account.totp.confirmed
					? "Authenticator app is set up."
					: account.totp.configured
						? "Authenticator app setup is not confirmed."
						: "No authenticator app is set up."}
			</p>
			<p className="text-sm opacity-75">
				{account.recovery_codes_left === 0
					? "No recovery codes left."
					: `Recovery codes left: ${account.recovery_codes_left}`}
			</p>
			{newCodes === null ? null : (
				<RecoveryCodes codes={newCodes} onDone={() => setNewCodes(null)} />
			)}
			{pending === null ? (
				account.totp.confirmed ? (
					<button
						type="button"
						className="btn btn-outline self-start"
						disabled={busy}
						onClick={start}
					>
						Replace second factor
					</button>
				) : (
					<button
						type="button"
						className="btn btn-primary self-start"
						disabled={busy}
						onClick={start}
					>
						Set up second factor
					</button>
				)
			) : (
				<div className="space-y-3">
					<div className="flex flex-col items-start gap-3 sm:flex-row">
						<QrCode
							text={totpAddress(account.user.handle, pending.secret)}
							label={`QR code for ${account.user.handle}'s authenticator app`}
						/>
						<div className="min-w-0">
							<p className="text-xs opacity-70">Secret</p>
							<code className="break-all rounded-box bg-base-200 px-2 py-1 text-sm">
								{pending.secret}
							</code>
						</div>
					</div>
					<p className="text-sm opacity-80">
						{account.totp.confirmed
							? "Your current authenticator app keeps working until you confirm this new one."
							: "Scan the QR code with your authenticator app, then enter the first code it shows."}
					</p>
					<div>
						<label className="label" htmlFor="account-new-code">
							Code from the new authenticator app
						</label>
						<input
							id="account-new-code"
							className="input w-full"
							autoComplete="one-time-code"
							value={newCode}
							onChange={(event) => setNewCode(event.target.value)}
						/>
					</div>
					<div className="flex flex-col gap-2 sm:flex-row">
						<button
							type="button"
							className="btn btn-primary"
							disabled={busy || newCode === ""}
							onClick={confirm}
						>
							Confirm new second factor
						</button>
						<button
							type="button"
							className="btn btn-ghost"
							onClick={() => {
								setPending(null);
								setNewCode("");
							}}
						>
							Cancel
						</button>
					</div>
				</div>
			)}
		</Card>
	);
}

function SessionsSection({
	account,
	reload,
	onProblem,
	onNotice,
	navigate,
}: {
	account: Account;
	reload: () => Promise<void>;
	onProblem: (text: string | null) => void;
	onNotice: (text: string | null) => void;
	navigate: ReturnType<typeof useNavigate>;
}) {
	const [busy, setBusy] = useState<string | null>(null);
	const others = account.sessions.filter((item) => !item.current).length;

	const end = (id: string, label: string, current: boolean) => {
		void ask(`End the session on ${label}? You will be signed out there.`, {
			ok: "End session",
		}).then(async (yes) => {
			if (!yes) {
				return;
			}
			setBusy(`end:${id}`);
			onProblem(null);
			onNotice(null);
			try {
				await revokeSession(id);
				if (current) {
					usePeople.getState().resetViewer();
					preferences.getState().clear();
					session.setState({ state: "signed-out" });
					void navigate({ to: "/login" });
					return;
				}
				await reload();
				onNotice("Session ended.");
			} catch (error) {
				onProblem(said(error));
			} finally {
				setBusy(null);
			}
		});
	};

	const endOthers = () => {
		void ask("End all other sessions? They will be signed out everywhere else.", {
			ok: "End others",
		}).then(async (yes) => {
			if (!yes) {
				return;
			}
			setBusy("others");
			onProblem(null);
			onNotice(null);
			try {
				const ended = await endOtherSessions();
				await reload();
				onNotice(ended === 1 ? "Ended 1 other session." : `Ended ${ended} other sessions.`);
			} catch (error) {
				onProblem(said(error));
			} finally {
				setBusy(null);
			}
		});
	};

	return (
		<Card title="Sessions" address={ACCOUNT_CARDS.sessions}>
			<ul className="space-y-2">
				{account.sessions.map((item) => (
					<li
						key={item.id}
						className="flex min-w-0 flex-col gap-2 rounded-box bg-base-200 p-3 sm:flex-row sm:items-center sm:justify-between"
					>
						<div className="min-w-0">
							<p className="font-medium break-words">
								{item.user_agent || "Unknown device"}{" "}
								{item.current ? <span className="badge badge-sm">This session</span> : null}
								{item.signed_in_with === "another_device" ? (
									<span className="badge badge-sm">signed in with another device</span>
								) : null}
							</p>
							<p className="text-xs break-all opacity-70">
								{item.ip} · started {when(item.created_at)} · last seen {when(item.last_seen_at)}
							</p>
						</div>
						<button
							type="button"
							className="btn btn-sm btn-outline self-start sm:self-auto"
							disabled={busy !== null}
							onClick={() => end(item.id, item.user_agent || "Unknown device", item.current)}
						>
							End session
						</button>
					</li>
				))}
			</ul>
			<div className="flex flex-wrap gap-2">
				<button
					type="button"
					className="btn btn-outline self-start"
					onClick={() => {
						void navigate({ to: "/another-device" });
					}}
				>
					Sign in another device
				</button>
				<button
					type="button"
					className="btn btn-outline self-start"
					disabled={busy !== null || others === 0}
					onClick={endOthers}
				>
					End all other sessions
				</button>
			</div>
		</Card>
	);
}

const CONNECTION_POLL_MS = 5_000;
const CONNECTION_POLL_LIMIT_MS = 10 * 60 * 1_000;

function AISetupSection({
	setup,
	grants,
	grantsLoaded,
	reloadGrants,
}: {
	setup: AISetupInfo;
	grants: readonly OAuthGrantInfo[];
	grantsLoaded: boolean;
	reloadGrants: () => Promise<void>;
}) {
	const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
	const [selectedKey, setSelectedKey] = useState(setup.programs[0]?.key ?? "");
	const [copiedStep, setCopiedStep] = useState<string | null>(null);
	const [failedStep, setFailedStep] = useState<string | null>(null);
	const [watching, setWatching] = useState(false);
	const [connected, setConnected] = useState<string | null>(null);
	const knownIds = useRef<Set<string> | null>(null);
	const startedAt = useRef(0);

	const startWatching = () => {
		knownIds.current = grantsLoaded ? new Set(grants.map((grant) => grant.id)) : null;
		startedAt.current = Date.now();
		setWatching(true);
		setConnected(null);
	};

	const copy = () => {
		startWatching();
		if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
			setCopyState("failed");
			return;
		}
		void navigator.clipboard
			.writeText(setup.text)
			.then(() => setCopyState("copied"))
			.catch(() => setCopyState("failed"));
	};

	useEffect(() => {
		if (!watching) {
			return;
		}
		const check = () => {
			if (Date.now() - startedAt.current >= CONNECTION_POLL_LIMIT_MS) {
				setWatching(false);
				return;
			}
			void reloadGrants();
		};
		const timer = window.setInterval(check, CONNECTION_POLL_MS);
		window.addEventListener("focus", check);
		document.addEventListener("visibilitychange", check);
		return () => {
			window.clearInterval(timer);
			window.removeEventListener("focus", check);
			document.removeEventListener("visibilitychange", check);
		};
	}, [watching, reloadGrants]);

	useEffect(() => {
		if (!grantsLoaded) {
			return;
		}
		if (knownIds.current === null) {
			if (watching) {
				knownIds.current = new Set(grants.map((grant) => grant.id));
			}
			return;
		}
		if (!watching) {
			return;
		}
		const known = knownIds.current;
		const fresh = grants.filter((grant) => !known.has(grant.id));
		if (fresh.length === 0) {
			return;
		}
		for (const grant of fresh) {
			known.add(grant.id);
		}
		const names = fresh.map((grant) => grant.client_name).join(", ");
		setConnected(`${names} ${fresh.length === 1 ? "is" : "are"} connected.`);
	}, [grants, grantsLoaded, watching]);

	const copyStep = (key: string, command: string) => {
		startWatching();
		setFailedStep(null);
		if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
			setCopiedStep(null);
			setFailedStep(key);
			return;
		}
		void navigator.clipboard
			.writeText(command)
			.then(() => {
				setCopiedStep(key);
				setFailedStep(null);
			})
			.catch(() => {
				setCopiedStep(null);
				setFailedStep(key);
			});
	};

	if (!setup.available) {
		return (
			<Card title="Set up with your AI">
				<p>{setup.text}</p>
			</Card>
		);
	}

	const selected =
		setup.programs.find((program) => program.key === selectedKey) ?? setup.programs[0];

	return (
		<Card title="Set up with your AI">
			<p className="text-sm opacity-80">
				Paste this prompt into your AI program, or follow a program's steps below by hand. After you
				allow the connection in the browser, the program appears under Connected programs here.
			</p>
			<section
				aria-label="AI setup prompt"
				className="max-h-96 overflow-auto rounded-box bg-base-200 p-3 text-xs break-words whitespace-pre-wrap"
			>
				<pre className="whitespace-pre-wrap">{setup.text}</pre>
			</section>
			<div className="flex flex-wrap gap-2">
				<button type="button" className="btn btn-sm" onClick={copy}>
					{copyState === "copied" ? "Copied" : "Copy prompt"}
				</button>
			</div>
			{copyState === "failed" ? (
				<p role="alert" className="text-sm text-error">
					Could not copy. Select the prompt and copy it by hand.
				</p>
			) : null}
			{connected === null ? null : (
				<output className="alert alert-success text-sm">{connected}</output>
			)}
			{setup.programs.length === 0 ? null : (
				<div className="space-y-2">
					<label className="flex items-center gap-2 text-sm">
						Your program
						<select
							className="select select-bordered select-sm"
							value={selected?.key ?? ""}
							onChange={(event) => {
								setSelectedKey(event.target.value);
								setCopiedStep(null);
							}}
						>
							{setup.programs.map((program) => (
								<option key={program.key} value={program.key}>
									{program.name}
								</option>
							))}
						</select>
					</label>
					{selected === undefined ? null : (
						<section
							aria-label={`${selected.name} steps`}
							className="space-y-2 rounded-box bg-base-200 p-3"
						>
							{selected.steps.length === 0 ? null : (
								<ol className="space-y-2">
									{selected.steps.map((step, index) => {
										const key = `${selected.key}:${index}`;
										return (
											<li key={key} className="flex flex-col gap-1">
												{step.command === null ? null : (
													<div className="flex flex-col gap-1 sm:flex-row sm:items-start">
														<code className="min-w-0 flex-1 text-xs break-words whitespace-pre-wrap">
															{step.command}
														</code>
														<button
															type="button"
															className="btn btn-xs self-start"
															aria-label={`Copy ${selected.name} step ${index + 1}`}
															onClick={() => copyStep(key, step.command ?? "")}
														>
															{copiedStep === key ? "Copied" : "Copy"}
														</button>
													</div>
												)}
												{failedStep === key ? (
													<p role="alert" className="text-sm text-error">
														{`Could not copy step ${index + 1}. Select the command and copy it by hand.`}
													</p>
												) : null}
												{step.text === null ? null : (
													<p className="text-sm break-words">{step.text}</p>
												)}
											</li>
										);
									})}
								</ol>
							)}
							{selected.note === null ? null : (
								<p className="text-sm opacity-80">{selected.note}</p>
							)}
						</section>
					)}
				</div>
			)}
		</Card>
	);
}

function ConnectedProgramsSection({
	grants,
	problem,
	reload,
	onProblem,
	onNotice,
}: {
	grants: readonly OAuthGrantInfo[];
	problem: string | null;
	reload: () => Promise<void>;
	onProblem: (text: string | null) => void;
	onNotice: (text: string | null) => void;
}) {
	const [busy, setBusy] = useState<string | null>(null);

	const disconnect = (grant: OAuthGrantInfo) => {
		void ask(`Disconnect the program "${grant.client_name}"? It will lose access to this hub.`, {
			ok: "Disconnect",
		}).then(async (yes) => {
			if (!yes) {
				return;
			}
			setBusy(`disconnect:${grant.id}`);
			onProblem(null);
			onNotice(null);
			try {
				await revokeOAuthGrant(grant.id);
				await reload();
				onNotice("Program disconnected.");
			} catch (error) {
				onProblem(said(error));
			} finally {
				setBusy(null);
			}
		});
	};

	return (
		<Card title="Connected programs">
			{problem !== null ? (
				<p role="alert" className="text-sm text-error">
					{problem}
				</p>
			) : grants.length === 0 ? (
				<p className="text-sm opacity-75">No connected programs yet.</p>
			) : (
				<ul className="space-y-2">
					{grants.map((grant) => (
						<li
							key={grant.id}
							className="flex min-w-0 flex-col gap-2 rounded-box bg-base-200 p-3 sm:flex-row sm:items-center sm:justify-between"
						>
							<div className="min-w-0">
								<p className="font-medium break-words">{grant.client_name}</p>
								<p className="text-xs opacity-80">
									{grant.workspace} · {scopesInWords(grant.scopes)}
								</p>
								<p className="text-xs opacity-70">
									Connected {when(grant.created_at)}
									{grant.last_used_at === null
										? " · last used never"
										: ` · last used ${when(grant.last_used_at)}`}
								</p>
							</div>
							<button
								type="button"
								className="btn btn-sm btn-outline self-start sm:self-auto"
								disabled={busy !== null}
								onClick={() => disconnect(grant)}
							>
								Disconnect
							</button>
						</li>
					))}
				</ul>
			)}
		</Card>
	);
}

const SCOPE_CHOICES = [
	{ value: "read", label: "Read", scopes: ["read"] },
	{ value: "write", label: "Read and write", scopes: ["read", "write"] },
	{ value: "admin", label: "Everything (admin included)", scopes: ["read", "write", "admin"] },
] as const;

type ScopeChoice = (typeof SCOPE_CHOICES)[number]["value"];
type WorkspaceChoice = "all" | "some";

function TokensSection({
	account,
	reload,
	onProblem,
	onNotice,
}: {
	account: Account;
	reload: () => Promise<void>;
	onProblem: (text: string | null) => void;
	onNotice: (text: string | null) => void;
}) {
	const [name, setName] = useState("");
	const [scopeChoice, setScopeChoice] = useState<ScopeChoice>("read");
	const [workspaceChoice, setWorkspaceChoice] = useState<WorkspaceChoice>("all");
	const [workspaces, setWorkspaces] = useState<string[]>([]);
	const [expires, setExpires] = useState("");
	const [issued, setIssued] = useState<string | null>(null);
	const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
	const [busy, setBusy] = useState<string | null>(null);
	const today = new Date();
	const minEnd = tokenMinDate(today);
	const maxEnd = tokenMaxDate(today);

	const toggle = (list: string[], value: string): string[] =>
		list.includes(value) ? list.filter((item) => item !== value) : [...list, value];

	const copyIssued = () => {
		if (issued === null) {
			return;
		}
		if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
			setCopyState("failed");
			return;
		}
		void navigator.clipboard
			.writeText(issued)
			.then(() => setCopyState("copied"))
			.catch(() => setCopyState("failed"));
	};

	const make = () => {
		const given = name.trim();
		if (given === "") {
			onProblem("Enter a name for the token.");
			return;
		}
		if (workspaceChoice === "some" && workspaces.length === 0) {
			onProblem("Choose at least one workspace for the token.");
			return;
		}
		const scopes = SCOPE_CHOICES.find((choice) => choice.value === scopeChoice)?.scopes ?? ["read"];
		let expiresAt: string | null = null;
		if (expires !== "") {
			expiresAt = tokenExpiresAt(expires, new Date());
			if (expiresAt === null) {
				onProblem("Enter a valid end date, or leave it empty.");
				return;
			}
		}
		setBusy("make");
		onProblem(null);
		onNotice(null);
		void createToken({
			name: given,
			scopes: [...scopes],
			workspaces: workspaceChoice === "all" ? null : workspaces,
			expires_at: expiresAt,
		})
			.then(async (answer) => {
				setIssued(answer.token);
				setCopyState("idle");
				setName("");
				setExpires("");
				await reload();
				onNotice("Token created.");
			})
			.catch((error: unknown) => onProblem(said(error)))
			.finally(() => setBusy(null));
	};

	const revoke = (id: string, tokenName: string) => {
		void ask(`Revoke the token "${tokenName}"? It will stop working at once.`, {
			ok: "Revoke token",
		}).then(async (yes) => {
			if (!yes) {
				return;
			}
			setBusy(`revoke:${id}`);
			onProblem(null);
			onNotice(null);
			try {
				await revokeToken(id);
				await reload();
				onNotice("Token revoked.");
			} catch (error) {
				onProblem(said(error));
			} finally {
				setBusy(null);
			}
		});
	};

	return (
		<Card title="Personal tokens">
			{issued === null ? null : (
				<div className="alert alert-warning flex-col items-start gap-2">
					<p className="text-sm font-medium">Copy this token now. It will not be shown again.</p>
					<code className="w-full break-all rounded-box bg-base-100 px-2 py-1 text-sm">
						{issued}
					</code>
					<div className="flex flex-wrap gap-2">
						<button type="button" className="btn btn-sm" onClick={copyIssued}>
							{copyState === "copied" ? "Copied" : "Copy token"}
						</button>
						<button type="button" className="btn btn-sm btn-ghost" onClick={() => setIssued(null)}>
							Dismiss
						</button>
					</div>
					{copyState === "failed" ? (
						<p role="alert" className="text-sm text-error">
							Could not copy. Select the token and copy it by hand.
						</p>
					) : null}
				</div>
			)}
			{account.tokens.length === 0 ? (
				<p className="text-sm opacity-75">No personal tokens yet.</p>
			) : (
				<ul className="space-y-2">
					{account.tokens.map((token) => (
						<li
							key={token.id}
							className="flex min-w-0 flex-col gap-2 rounded-box bg-base-200 p-3 sm:flex-row sm:items-center sm:justify-between"
						>
							<div className="min-w-0">
								<p className="font-medium break-words">
									{token.name} <code className="text-xs opacity-70">{token.prefix}…</code>
								</p>
								<p className="text-xs break-words opacity-70">
									{token.scopes.join(", ")} ·{" "}
									{token.workspaces === null
										? "All workspaces"
										: token.workspaces.length === 0
											? "No workspaces"
											: token.workspaces.join(", ")}{" "}
									· ends {whenDate(token.expires_at)} ·{" "}
									{token.last_used_at === null
										? "Never used"
										: `Last used ${whenDate(token.last_used_at)}`}
								</p>
							</div>
							<button
								type="button"
								className="btn btn-sm btn-outline self-start sm:self-auto"
								disabled={busy !== null}
								onClick={() => revoke(token.id, token.name)}
							>
								Revoke token
							</button>
						</li>
					))}
				</ul>
			)}
			<form
				className="space-y-3 border-t border-base-300 pt-3"
				onSubmit={(event) => {
					event.preventDefault();
					make();
				}}
			>
				<div>
					<label className="label" htmlFor="account-token-name">
						Token name
					</label>
					<input
						id="account-token-name"
						className="input w-full"
						value={name}
						onChange={(event) => setName(event.target.value)}
					/>
				</div>
				<fieldset>
					<legend className="label">Permissions</legend>
					<div className="flex flex-wrap gap-4">
						{SCOPE_CHOICES.map((choice) => (
							<label key={choice.value} className="flex items-center gap-2 text-sm">
								<input
									type="radio"
									name="account-token-scope"
									className="radio radio-sm"
									checked={scopeChoice === choice.value}
									onChange={() => setScopeChoice(choice.value)}
								/>
								{choice.label}
							</label>
						))}
					</div>
				</fieldset>
				<fieldset>
					<legend className="label">Workspaces</legend>
					<div className="flex flex-wrap gap-4">
						<label className="flex items-center gap-2 text-sm">
							<input
								type="radio"
								name="account-token-workspaces"
								className="radio radio-sm"
								checked={workspaceChoice === "all"}
								onChange={() => setWorkspaceChoice("all")}
							/>
							All my workspaces
						</label>
						<label className="flex items-center gap-2 text-sm">
							<input
								type="radio"
								name="account-token-workspaces"
								className="radio radio-sm"
								checked={workspaceChoice === "some"}
								disabled={account.memberships.length === 0}
								onChange={() => setWorkspaceChoice("some")}
							/>
							Only these
						</label>
					</div>
					{workspaceChoice === "some" ? (
						account.memberships.length === 0 ? (
							<p className="mt-1 text-xs opacity-70">No workspaces; the token reaches none.</p>
						) : (
							<div className="mt-2 flex flex-wrap gap-4">
								{account.memberships.map((membership) => (
									<label key={membership.workspace} className="flex items-center gap-2 text-sm">
										<input
											type="checkbox"
											className="checkbox checkbox-sm"
											checked={workspaces.includes(membership.workspace)}
											onChange={() =>
												setWorkspaces((current) => toggle(current, membership.workspace))
											}
										/>
										{membership.workspace}
									</label>
								))}
							</div>
						)
					) : null}
				</fieldset>
				<div>
					<label className="label" htmlFor="account-token-expires">
						End date
					</label>
					<input
						id="account-token-expires"
						className="input w-full"
						type="date"
						min={minEnd}
						max={maxEnd}
						value={expires}
						onChange={(event) => setExpires(event.target.value)}
					/>
					<p className="mt-1 text-xs opacity-60">Empty: 90 days; at most a year.</p>
				</div>
				<button type="submit" className="btn btn-primary" disabled={busy !== null}>
					Make token
				</button>
			</form>
		</Card>
	);
}
