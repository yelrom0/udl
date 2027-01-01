/**
 * The people pages' client: sign-in, invitations and the account routes (32.4). The routes are
 * plain JSON and answer refusals as `{detail, hint}` or `{message, hint, retry_after}`; one
 * `PeopleError` carries the server's own words, and nothing here stores a secret.
 */

import { type Answer, count as countOrNull, shape, textOrNull } from "@udl/ui-sdk/read";
import * as z from "zod/mini";
import { askConfirmation, ConfirmationCancelled } from "../stores/confirmation";
import { workspaceFetch } from "../workspace";

export class PeopleError extends Error {
	readonly status: number;
	readonly retryAfter: number | null;
	readonly code: string | null;
	readonly hint: string | null;

	constructor(
		message: string,
		status = 0,
		retryAfter: number | null = null,
		code: string | null = null,
		hint: string | null = null,
	) {
		super(message);
		this.name = "PeopleError";
		this.status = status;
		this.retryAfter = retryAfter;
		this.code = code;
		this.hint = hint;
	}
}

/*
 * What udl answers, as schemas. They are strict, unlike the pages' own reading: an answer about
 * somebody's account that isn't what it should be is refused, in the words each part is given.
 */
const text = (what: string) => z.string(what);
const flag = (what: string) => z.boolean(what);
const number = (what: string) => z.number(what);
const list = <One extends z.core.$ZodType>(what: string, one: One) => z.array(one, what);
const texts = (what: string) => list(what, text(what));
const object = <Fields extends z.core.$ZodLooseShape>(what: string, fields: Fields) =>
	z.object(fields, what);
/** `one`, or null when it is null or wasn't sent. */
const optional = <One extends z.core.$ZodType>(one: One) => z._default(z.nullable(one), null);

const InviteInfo = object("invite", {
	workspace: text("workspace"),
	role: text("role"),
	email: text("email"),
	expires_at: text("expires_at"),
});
export type InviteInfo = Answer<typeof InviteInfo>;

const AccountUser = object("user", {
	handle: text("handle"),
	display_name: text("display_name"),
	email: optional(text("email")),
	status: text("status"),
	hub_admin: flag("hub_admin"),
	default_workspace: optional(text("default_workspace")),
});
export type AccountUser = Answer<typeof AccountUser>;

const MembershipInfo = object("membership", {
	workspace: text("workspace"),
	role: text("role"),
});
export type MembershipInfo = Answer<typeof MembershipInfo>;

const PasskeyInfo = object("passkey", {
	id: text("passkey id"),
	credential_id: text("credential id"),
	name: text("passkey name"),
	transports: texts("transports"),
	rp_id: text("rp_id"),
	sign_count: number("sign_count"),
	created_at: text("created_at"),
	last_used_at: optional(text("last_used_at")),
});
export type PasskeyInfo = Answer<typeof PasskeyInfo>;

const SessionInfo = object("session", {
	id: text("session id"),
	ip: text("ip"),
	user_agent: text("user_agent"),
	created_at: text("created_at"),
	last_seen_at: text("last_seen_at"),
	expires_at: text("expires_at"),
	current: flag("current"),
	signed_in_with: optional(text("signed_in_with")),
});
export type SessionInfo = Answer<typeof SessionInfo>;

const TokenInfo = object("token", {
	id: text("token id"),
	name: text("token name"),
	prefix: text("token prefix"),
	scopes: texts("scopes"),
	workspaces: optional(texts("workspaces")),
	created_at: text("created_at"),
	expires_at: text("expires_at"),
	last_used_at: optional(text("last_used_at")),
});
export type TokenInfo = Answer<typeof TokenInfo>;

const AIStepInfo = object("ai program step", {
	command: optional(text("ai program step command")),
	text: optional(text("ai program step text")),
});
export type AIStepInfo = Answer<typeof AIStepInfo>;

const AIProgramInfo = object("ai program", {
	key: text("ai program key"),
	name: text("ai program name"),
	steps: list("ai program steps", AIStepInfo),
	note: optional(text("ai program note")),
});
export type AIProgramInfo = Answer<typeof AIProgramInfo>;

const AISetupInfo = object("ai setup", {
	available: flag("ai setup available"),
	text: text("ai setup text"),
	address: text("ai setup address"),
	workspace: text("ai setup workspace"),
	hub: flag("ai setup hub"),
	check_operation: text("ai setup check operation"),
	programs: list("ai setup programs", AIProgramInfo),
});
export type AISetupInfo = Answer<typeof AISetupInfo>;

const Account = object("account", {
	user: AccountUser,
	ai_setup: AISetupInfo,
	memberships: list("memberships", MembershipInfo),
	passkeys: list("passkeys", PasskeyInfo),
	has_password: flag("has_password"),
	recovery_codes_left: number("recovery_codes_left"),
	totp: object("totp", {
		configured: flag("totp configured"),
		confirmed: flag("totp confirmed"),
	}),
	sessions: list("sessions", SessionInfo),
	tokens: list("tokens", TokenInfo),
	reads: texts("reads"),
	manages: texts("manages"),
	signed_in_with: optional(text("signed_in_with")),
});
export type Account = Answer<typeof Account>;

const TokenIssued = object("token", {
	token: text("token"),
	access_token: TokenInfo,
});
export type TokenIssued = Answer<typeof TokenIssued>;

const PasswordInviteStart = object("password setup", {
	secret: text("secret"),
	expires_at: text("expires_at"),
});
export type PasswordInviteStart = Answer<typeof PasswordInviteStart>;

const PasswordInviteAccepted = object("invitation", {
	user: text("user"),
	workspace: text("workspace"),
	role: text("role"),
	recovery_codes: texts("recovery codes"),
});
export type PasswordInviteAccepted = Answer<typeof PasswordInviteAccepted>;

const PasskeyInviteStart = object("passkey setup", {
	user: text("user"),
	options: z._default(z.unknown(), null),
});
export type PasskeyInviteStart = Answer<typeof PasskeyInviteStart>;

const OAuthGrantInfo = object("connected program", {
	id: text("program id"),
	client_name: text("program name"),
	workspace: text("workspace"),
	scopes: texts("scopes"),
	created_at: text("created_at"),
	last_used_at: optional(text("last_used_at")),
});
export type OAuthGrantInfo = Answer<typeof OAuthGrantInfo>;

const OAuthRequestInfo = object("authorization request", {
	client_name: text("program name"),
	redirect_host: text("program host"),
	local: flag("local"),
	workspaces: texts("workspaces"),
	scopes: texts("scopes"),
	approved: flag("approved"),
	workspace: optional(text("workspace")),
	refusal: optional(text("refusal")),
});
export type OAuthRequestInfo = Answer<typeof OAuthRequestInfo>;

const DevicePageInfo = object("device sign-in", {
	client_name: text("program name"),
	name: text("device name"),
	scopes: texts("scopes"),
	workspaces: texts("workspaces"),
});
export type DevicePageInfo = Answer<typeof DevicePageInfo>;

/** `body` as `schema` reads it, or an error that says which part was not as it should be. */
function read<Schema extends z.core.$ZodType>(schema: Schema, body: unknown): z.output<Schema> {
	const found = z.safeParse(schema, body);
	if (!found.success) {
		throw new PeopleError(`udl gave an unexpected answer (${found.error.issues[0]?.message})`);
	}
	return found.data;
}

/** The ways udl says no: a route's own, and FastAPI's. */
const Refusal = shape({
	message: textOrNull,
	detail: textOrNull,
	hint: textOrNull,
	retry_after: countOrNull,
	code: textOrNull,
});

function refusal(
	body: unknown,
	status: number,
): { message: string; retryAfter: number | null; code: string | null; hint: string | null } {
	const said = Refusal.parse(body);
	const message = said.message ?? said.detail;
	if (message !== null) {
		return { message, retryAfter: said.retry_after, code: said.code, hint: said.hint };
	}
	return {
		message:
			status === 429
				? "Too many attempts; try again later."
				: `udl answered ${status} without a message.`,
		retryAfter: null,
		code: null,
		hint: null,
	};
}

async function request(
	path: string,
	options: { method?: string; body?: unknown; confirm?: boolean } = {},
): Promise<unknown> {
	const method = options.method ?? "GET";
	const headers: Record<string, string> = {};
	if (options.body !== undefined) {
		headers["Content-Type"] = "application/json";
	}
	if (method !== "GET") {
		headers["X-UDL-CSRF"] = "1";
	}
	let answer: Response;
	try {
		answer = await workspaceFetch(path, {
			method,
			credentials: "same-origin",
			headers,
			...(options.body === undefined ? {} : { body: JSON.stringify(options.body) }),
		});
	} catch {
		throw new PeopleError("udl could not be reached. Check that it is running, then try again.");
	}
	let body: unknown = null;
	try {
		body = await answer.json();
	} catch {
		body = null;
	}
	if (!answer.ok) {
		const { message, retryAfter, code, hint } = refusal(body, answer.status);
		const error = new PeopleError(message, answer.status, retryAfter, code, hint);
		if (error.code === "confirmation_required" && options.confirm !== false) {
			if (await askConfirmation()) {
				return request(path, { ...options, confirm: false });
			}
			throw new ConfirmationCancelled();
		}
		throw error;
	}
	return body;
}

export function said(error: unknown): string | null {
	if (error instanceof ConfirmationCancelled) {
		return null;
	}
	if (error instanceof PeopleError) {
		let text = error.message;
		if (error.hint !== null && error.hint !== "") {
			text += ` (${error.hint})`;
		}
		if (error.retryAfter !== null && error.retryAfter > 0) {
			text += ` Try again in ${Math.ceil(error.retryAfter)} seconds.`;
		}
		return text;
	}
	if (error instanceof Error) {
		return error.message;
	}
	return String(error);
}

const Methods = object("methods", { people: flag("people"), oauth: flag("oauth") });

export async function getMethods(): Promise<{ people: boolean; oauth: boolean }> {
	return read(Methods, await request("/auth/methods"));
}

export async function signInPerson(user: string, password: string, code: string): Promise<void> {
	await request("/auth/sign-in", { method: "POST", body: { user, password, code } });
}

export async function passkeySignInOptions(user: string): Promise<unknown> {
	const body = user === "" ? {} : { user };
	return read(
		z.looseObject({}, "options"),
		await request("/auth/passkeys/sign-in/options", { method: "POST", body }),
	);
}

export async function passkeySignInVerify(credential: unknown): Promise<void> {
	await request("/auth/passkeys/sign-in/verify", { method: "POST", body: { credential } });
}

export async function lookupInvite(token: string): Promise<InviteInfo> {
	return read(
		InviteInfo,
		await request("/auth/invite/lookup", { method: "POST", body: { token } }),
	);
}

export async function startPasswordInvite(token: string): Promise<PasswordInviteStart> {
	return read(
		PasswordInviteStart,
		await request("/auth/invite/password/options", { method: "POST", body: { token } }),
	);
}

export async function acceptPasswordInvite(input: {
	token: string;
	handle: string;
	display_name: string;
	password: string;
	code: string;
}): Promise<PasswordInviteAccepted> {
	return read(
		PasswordInviteAccepted,
		await request("/auth/invite/accept", { method: "POST", body: input }),
	);
}

export async function startPasskeyInvite(
	token: string,
	handle: string,
	displayName: string,
): Promise<PasskeyInviteStart> {
	return read(
		PasskeyInviteStart,
		await request("/auth/invite/passkey/options", {
			method: "POST",
			body: { token, handle, display_name: displayName },
		}),
	);
}

export async function finishPasskeyInvite(
	token: string,
	credential: unknown,
	name = "Passkey",
): Promise<void> {
	await request("/auth/invite/passkey/verify", {
		method: "POST",
		body: { token, credential, name },
	});
}

const ResetInfo = object("reset", {
	user: text("user"),
	display_name: text("display_name"),
	expires_at: text("expires_at"),
});
export type ResetInfo = Answer<typeof ResetInfo>;

export async function lookupReset(token: string): Promise<ResetInfo> {
	return read(ResetInfo, await request("/auth/reset/lookup", { method: "POST", body: { token } }));
}

export async function startPasswordReset(token: string): Promise<PasswordInviteStart> {
	return read(
		PasswordInviteStart,
		await request("/auth/reset/password/options", { method: "POST", body: { token } }),
	);
}

const PasswordReset = object("reset", {
	user: text("user"),
	recovery_codes: texts("recovery codes"),
});

export async function acceptPasswordReset(input: {
	token: string;
	password: string;
	code: string;
}): Promise<{ user: string; recovery_codes: readonly string[] }> {
	return read(
		PasswordReset,
		await request("/auth/reset/password/accept", { method: "POST", body: input }),
	);
}

export async function startPasskeyReset(token: string): Promise<PasskeyInviteStart> {
	return read(
		PasskeyInviteStart,
		await request("/auth/reset/passkey/options", { method: "POST", body: { token } }),
	);
}

export async function finishPasskeyReset(
	token: string,
	credential: unknown,
	name = "Passkey",
): Promise<void> {
	await request("/auth/reset/passkey/verify", {
		method: "POST",
		body: { token, credential, name },
	});
}

const ConfirmOptions = object("confirmation options", {
	password: flag("password"),
	totp: flag("totp"),
	passkeys: list("passkeys", PasskeyInfo),
	passkey: z._default(z.unknown(), null),
});
export type ConfirmOptions = Answer<typeof ConfirmOptions>;

export async function getConfirmOptions(): Promise<ConfirmOptions> {
	return read(
		ConfirmOptions,
		await request("/auth/account/confirm/options", { method: "POST", body: {} }),
	);
}

export async function confirmWithPassword(password: string, code: string): Promise<void> {
	await request("/auth/account/confirm", {
		method: "POST",
		body: { password, code: code === "" ? null : code },
		confirm: false,
	});
}

export async function confirmWithPasskey(credential: unknown): Promise<void> {
	await request("/auth/account/confirm", {
		method: "POST",
		body: { credential },
		confirm: false,
	});
}

export async function getAccount(): Promise<Account> {
	return read(Account, await request("/auth/account"));
}

export async function registerPasskeyOptions(user: string): Promise<unknown> {
	return read(
		z.looseObject({}, "passkey options"),
		await request("/auth/passkeys/register/options", { method: "POST", body: { user } }),
	);
}

export async function verifyPasskeyRegistration(
	user: string,
	credential: unknown,
	name: string,
): Promise<void> {
	await request("/auth/passkeys/register/verify", {
		method: "POST",
		body: { user, credential, name },
	});
}

export async function changePassword(newPassword: string): Promise<number> {
	const body = read(
		object("password change", { ended_sessions: number("ended_sessions") }),
		await request("/auth/account/password", {
			method: "POST",
			body: { new_password: newPassword },
		}),
	);
	return body.ended_sessions;
}

const TotpSetup = object("second factor setup", {
	secret: text("secret"),
	recovery_codes: texts("recovery codes"),
});

export async function startTotpSetup(): Promise<{
	secret: string;
	recovery_codes: readonly string[];
}> {
	return read(
		TotpSetup,
		await request("/auth/account/totp/setup", {
			method: "POST",
			body: {},
		}),
	);
}

export async function confirmTotp(code: string): Promise<void> {
	await request("/auth/account/totp/confirm", { method: "POST", body: { code } });
}

export async function startAddPassword(): Promise<{ secret: string }> {
	return read(
		object("password setup", { secret: text("secret") }),
		await request("/auth/account/password/setup", {
			method: "POST",
			body: {},
		}),
	);
}

export async function confirmAddPassword(
	password: string,
	code: string,
): Promise<readonly string[]> {
	const body = read(
		object("password confirmation", { recovery_codes: texts("recovery codes") }),
		await request("/auth/account/password/confirm", {
			method: "POST",
			body: { password, code },
		}),
	);
	return body.recovery_codes;
}

export async function endOtherSessions(): Promise<number> {
	const body = read(
		object("sign out others", { ended_sessions: number("ended_sessions") }),
		await request("/auth/account/sessions/sign-out-others", { method: "POST", body: {} }),
	);
	return body.ended_sessions;
}

export async function revokeSession(id: string): Promise<void> {
	await request(`/auth/account/sessions/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function createToken(input: {
	name: string;
	scopes: readonly string[];
	workspaces: readonly string[] | null;
	expires_at: string | null;
}): Promise<TokenIssued> {
	return read(TokenIssued, await request("/auth/account/tokens", { method: "POST", body: input }));
}

export async function revokeToken(id: string): Promise<void> {
	await request(`/auth/account/tokens/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function removePasskey(credentialId: string): Promise<boolean> {
	const body = read(
		object("passkey removal", { signed_out: flag("signed_out") }),
		await request(`/auth/account/passkeys/${encodeURIComponent(credentialId)}`, {
			method: "DELETE",
		}),
	);
	return body.signed_out;
}

export async function renamePasskey(credentialId: string, name: string): Promise<void> {
	await request(`/auth/account/passkeys/${encodeURIComponent(credentialId)}`, {
		method: "PATCH",
		body: { name },
	});
}

export async function getOAuthGrants(): Promise<OAuthGrantInfo[]> {
	const body = read(
		object("connected programs", { grants: list("grants", OAuthGrantInfo) }),
		await request("/auth/account/oauth/grants"),
	);
	return body.grants;
}

export async function revokeOAuthGrant(id: string): Promise<void> {
	await request(`/auth/account/oauth/grants/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function getOAuthRequest(id: string): Promise<OAuthRequestInfo> {
	return read(OAuthRequestInfo, await request(`/auth/oauth/requests/${encodeURIComponent(id)}`));
}

export interface OAuthAnswer {
	/** Where the program waits: a loopback address for a program on this computer. */
	readonly redirectTo: string;
	/** How many seconds the code in that address works (0 when the request was refused). */
	readonly expiresIn: number;
}

const OAuthAnswered = object("authorization answer", {
	redirect_to: text("redirect address"),
	expires_in: z._default(
		z.number("how long the address works").check(z.nonnegative("how long the address works")),
		0,
	),
});

export async function answerOAuthRequest(
	id: string,
	input: { allow: boolean; workspace?: string; scopes?: readonly string[] },
): Promise<OAuthAnswer> {
	const body = read(
		OAuthAnswered,
		await request(`/auth/oauth/requests/${encodeURIComponent(id)}`, {
			method: "POST",
			body: input,
		}),
	);
	return { redirectTo: body.redirect_to, expiresIn: body.expires_in };
}

export async function getDevicePage(code: string): Promise<DevicePageInfo> {
	return read(
		DevicePageInfo,
		await request(`/auth/oauth/device?user_code=${encodeURIComponent(code)}`),
	);
}

export async function answerDevice(
	code: string,
	input: { allow: boolean; workspace?: string; scopes?: readonly string[] },
): Promise<string> {
	const body = read(
		object("device answer", { status: text("status") }),
		await request("/auth/oauth/device", {
			method: "POST",
			body: { user_code: code, ...input },
		}),
	);
	return body.status;
}

const DeviceSignInStart = object("device sign-in", {
	link: text("link"),
	code: text("code"),
	number: text("number"),
	expires_at: text("expiry"),
	url: text("link"),
});
export type DeviceSignInStart = Answer<typeof DeviceSignInStart>;

const DeviceSignInInspect = object("device sign-in", {
	browser: text("browser"),
	address: text("address"),
	asked_at: text("asked at"),
	expires_at: text("expiry"),
	numbers: optional(list("numbers", text("number"))),
});
export type DeviceSignInInspect = Answer<typeof DeviceSignInInspect>;

const DeviceSignInState = z.discriminatedUnion(
	"state",
	[
		z.object({ state: z.literal("pending") }),
		z.object({ state: z.literal("signed_in"), user: text("user") }),
		z.object({ state: z.literal("refused"), message: text("message") }),
	],
	"device sign-in state",
);
export type DeviceSignInState = Answer<typeof DeviceSignInState>;

export async function startDeviceSignIn(): Promise<DeviceSignInStart> {
	return read(DeviceSignInStart, await request("/auth/device/start", { method: "POST", body: {} }));
}

export async function deviceSignInStatus(): Promise<DeviceSignInState> {
	return read(
		DeviceSignInState,
		await request("/auth/device/status", { method: "POST", body: {} }),
	);
}

export async function inspectDeviceSignIn(given: {
	link?: string;
	code?: string;
}): Promise<DeviceSignInInspect> {
	return read(
		DeviceSignInInspect,
		await request("/auth/device/inspect", { method: "POST", body: given }),
	);
}

export async function answerDeviceSignIn(given: {
	link?: string;
	code?: string;
	number?: string;
	allow: boolean;
}): Promise<boolean> {
	const body = read(
		object("device sign-in answer", { approved: flag("approved") }),
		await request("/auth/device/approve", { method: "POST", body: given }),
	);
	return body.approved;
}

const AccessNoticeInfo = object("access notice", {
	id: text("id"),
	what: text("what"),
	workspace: optional(text("workspace")),
	by: text("by"),
	at: text("at"),
	seen: flag("seen"),
});
export type AccessNoticeInfo = Answer<typeof AccessNoticeInfo>;

const AccessNotices = object("access notices", {
	notices: list("notices", AccessNoticeInfo),
	unseen: number("unseen"),
});
export type AccessNotices = Answer<typeof AccessNotices>;

const SeenNotices = object("seen notices", { marked: number("marked"), unseen: number("unseen") });

export async function getAccessNotices(): Promise<AccessNotices> {
	return read(AccessNotices, await request("/hub/notices"));
}

export async function markAccessNoticesSeen(): Promise<{ marked: number; unseen: number }> {
	return read(SeenNotices, await request("/hub/notices/seen", { method: "POST", body: {} }));
}
