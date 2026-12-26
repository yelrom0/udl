/**
 * The people pages' client: sign-in, invitations and the account routes (32.4). The routes are
 * plain JSON and answer refusals as `{detail, hint}` or `{message, hint, retry_after}`; one
 * `PeopleError` carries the server's own words, and nothing here stores a secret.
 */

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

export interface InviteInfo {
	readonly workspace: string;
	readonly role: string;
	readonly email: string;
	readonly expires_at: string;
}

export interface AccountUser {
	readonly handle: string;
	readonly display_name: string;
	readonly email: string | null;
	readonly status: string;
	readonly hub_admin: boolean;
	readonly default_workspace: string | null;
}

export interface MembershipInfo {
	readonly workspace: string;
	readonly role: string;
}

export interface PasskeyInfo {
	readonly id: string;
	readonly credential_id: string;
	readonly name: string;
	readonly transports: readonly string[];
	readonly rp_id: string;
	readonly sign_count: number;
	readonly created_at: string;
	readonly last_used_at: string | null;
}

export interface SessionInfo {
	readonly id: string;
	readonly ip: string;
	readonly user_agent: string;
	readonly created_at: string;
	readonly last_seen_at: string;
	readonly expires_at: string;
	readonly current: boolean;
	readonly signed_in_with: string | null;
}

export interface TokenInfo {
	readonly id: string;
	readonly name: string;
	readonly prefix: string;
	readonly scopes: readonly string[];
	readonly workspaces: readonly string[] | null;
	readonly created_at: string;
	readonly expires_at: string;
	readonly last_used_at: string | null;
}

export interface AIStepInfo {
	readonly command: string | null;
	readonly text: string | null;
}

export interface AIProgramInfo {
	readonly key: string;
	readonly name: string;
	readonly steps: readonly AIStepInfo[];
	readonly note: string | null;
}

export interface AISetupInfo {
	readonly available: boolean;
	readonly text: string;
	readonly address: string;
	readonly workspace: string;
	readonly hub: boolean;
	readonly check_operation: string;
	readonly programs: readonly AIProgramInfo[];
}

export interface Account {
	readonly user: AccountUser;
	readonly ai_setup: AISetupInfo;
	readonly memberships: readonly MembershipInfo[];
	readonly passkeys: readonly PasskeyInfo[];
	readonly has_password: boolean;
	readonly recovery_codes_left: number;
	readonly totp: { readonly configured: boolean; readonly confirmed: boolean };
	readonly sessions: readonly SessionInfo[];
	readonly tokens: readonly TokenInfo[];
	readonly reads: readonly string[];
	readonly manages: readonly string[];
	readonly signed_in_with: string | null;
}

export interface TokenIssued {
	readonly token: string;
	readonly access_token: TokenInfo;
}

export interface PasswordInviteStart {
	readonly secret: string;
	readonly expires_at: string;
}

export interface PasswordInviteAccepted {
	readonly user: string;
	readonly workspace: string;
	readonly role: string;
	readonly recovery_codes: readonly string[];
}

export interface PasskeyInviteStart {
	readonly user: string;
	readonly options: unknown;
}

export interface OAuthGrantInfo {
	readonly id: string;
	readonly client_name: string;
	readonly workspace: string;
	readonly scopes: readonly string[];
	readonly created_at: string;
	readonly last_used_at: string | null;
}

export interface OAuthRequestInfo {
	readonly client_name: string;
	readonly redirect_host: string;
	readonly local: boolean;
	readonly workspaces: readonly string[];
	readonly scopes: readonly string[];
	readonly approved: boolean;
	readonly workspace: string | null;
	readonly refusal: string | null;
}

export interface DevicePageInfo {
	readonly client_name: string;
	readonly name: string;
	readonly scopes: readonly string[];
	readonly workspaces: readonly string[];
}

function isObject(value: unknown): value is Record<string, unknown> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function text(value: unknown, what: string): string {
	if (typeof value !== "string") {
		throw new PeopleError(`udl gave an unexpected answer (${what})`);
	}
	return value;
}

function optionalText(value: unknown, what: string): string | null {
	if (value === null || value === undefined) {
		return null;
	}
	return text(value, what);
}

function flag(value: unknown, what: string): boolean {
	if (typeof value !== "boolean") {
		throw new PeopleError(`udl gave an unexpected answer (${what})`);
	}
	return value;
}

function number(value: unknown, what: string): number {
	if (typeof value !== "number") {
		throw new PeopleError(`udl gave an unexpected answer (${what})`);
	}
	return value;
}

function object(value: unknown, what: string): Record<string, unknown> {
	if (!isObject(value)) {
		throw new PeopleError(`udl gave an unexpected answer (${what})`);
	}
	return value;
}

function list(value: unknown, what: string): unknown[] {
	if (!Array.isArray(value)) {
		throw new PeopleError(`udl gave an unexpected answer (${what})`);
	}
	return value;
}

function strings(value: unknown, what: string): string[] {
	return list(value, what).map((item) => text(item, what));
}

function refusal(
	body: unknown,
	status: number,
): { message: string; retryAfter: number | null; code: string | null; hint: string | null } {
	if (isObject(body)) {
		const message =
			typeof body.message === "string"
				? body.message
				: typeof body.detail === "string"
					? body.detail
					: null;
		const hint = typeof body.hint === "string" ? body.hint : null;
		const retryAfter = typeof body.retry_after === "number" ? body.retry_after : null;
		const code = typeof body.code === "string" ? body.code : null;
		if (message !== null) {
			return { message, retryAfter, code, hint };
		}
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

export async function getMethods(): Promise<{ people: boolean; oauth: boolean }> {
	const body = object(await request("/auth/methods"), "methods");
	return {
		people: flag(body.people, "people"),
		oauth: flag(body.oauth, "oauth"),
	};
}

export async function signInPerson(user: string, password: string, code: string): Promise<void> {
	await request("/auth/sign-in", { method: "POST", body: { user, password, code } });
}

export async function passkeySignInOptions(user: string): Promise<unknown> {
	const body = user === "" ? {} : { user };
	return object(
		await request("/auth/passkeys/sign-in/options", { method: "POST", body }),
		"options",
	);
}

export async function passkeySignInVerify(credential: unknown): Promise<void> {
	await request("/auth/passkeys/sign-in/verify", { method: "POST", body: { credential } });
}

export async function lookupInvite(token: string): Promise<InviteInfo> {
	const body = object(
		await request("/auth/invite/lookup", { method: "POST", body: { token } }),
		"invite",
	);
	return {
		workspace: text(body.workspace, "workspace"),
		role: text(body.role, "role"),
		email: text(body.email, "email"),
		expires_at: text(body.expires_at, "expires_at"),
	};
}

export async function startPasswordInvite(token: string): Promise<PasswordInviteStart> {
	const body = object(
		await request("/auth/invite/password/options", { method: "POST", body: { token } }),
		"password setup",
	);
	return {
		secret: text(body.secret, "secret"),
		expires_at: text(body.expires_at, "expires_at"),
	};
}

export async function acceptPasswordInvite(input: {
	token: string;
	handle: string;
	display_name: string;
	password: string;
	code: string;
}): Promise<PasswordInviteAccepted> {
	const body = object(
		await request("/auth/invite/accept", { method: "POST", body: input }),
		"invitation",
	);
	return {
		user: text(body.user, "user"),
		workspace: text(body.workspace, "workspace"),
		role: text(body.role, "role"),
		recovery_codes: strings(body.recovery_codes, "recovery codes"),
	};
}

export async function startPasskeyInvite(
	token: string,
	handle: string,
	displayName: string,
): Promise<PasskeyInviteStart> {
	const body = object(
		await request("/auth/invite/passkey/options", {
			method: "POST",
			body: { token, handle, display_name: displayName },
		}),
		"passkey setup",
	);
	return { user: text(body.user, "user"), options: body.options };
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

export interface ResetInfo {
	user: string;
	display_name: string;
	expires_at: string;
}

export async function lookupReset(token: string): Promise<ResetInfo> {
	const body = object(
		await request("/auth/reset/lookup", { method: "POST", body: { token } }),
		"reset",
	);
	return {
		user: text(body.user, "user"),
		display_name: text(body.display_name, "display_name"),
		expires_at: text(body.expires_at, "expires_at"),
	};
}

export async function startPasswordReset(token: string): Promise<PasswordInviteStart> {
	const body = object(
		await request("/auth/reset/password/options", { method: "POST", body: { token } }),
		"password setup",
	);
	return {
		secret: text(body.secret, "secret"),
		expires_at: text(body.expires_at, "expires_at"),
	};
}

export async function acceptPasswordReset(input: {
	token: string;
	password: string;
	code: string;
}): Promise<{ user: string; recovery_codes: readonly string[] }> {
	const body = object(
		await request("/auth/reset/password/accept", { method: "POST", body: input }),
		"reset",
	);
	return {
		user: text(body.user, "user"),
		recovery_codes: strings(body.recovery_codes, "recovery codes"),
	};
}

export async function startPasskeyReset(token: string): Promise<PasskeyInviteStart> {
	const body = object(
		await request("/auth/reset/passkey/options", { method: "POST", body: { token } }),
		"passkey setup",
	);
	return { user: text(body.user, "user"), options: body.options };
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

function parseUser(value: unknown): AccountUser {
	const user = object(value, "user");
	return {
		handle: text(user.handle, "handle"),
		display_name: text(user.display_name, "display_name"),
		email: optionalText(user.email, "email"),
		status: text(user.status, "status"),
		hub_admin: flag(user.hub_admin, "hub_admin"),
		default_workspace: optionalText(user.default_workspace, "default_workspace"),
	};
}

function parsePasskey(value: unknown): PasskeyInfo {
	const passkey = object(value, "passkey");
	return {
		id: text(passkey.id, "passkey id"),
		credential_id: text(passkey.credential_id, "credential id"),
		name: text(passkey.name, "passkey name"),
		transports: strings(passkey.transports, "transports"),
		rp_id: text(passkey.rp_id, "rp_id"),
		sign_count: number(passkey.sign_count, "sign_count"),
		created_at: text(passkey.created_at, "created_at"),
		last_used_at: optionalText(passkey.last_used_at, "last_used_at"),
	};
}

function parseSession(value: unknown): SessionInfo {
	const session = object(value, "session");
	return {
		id: text(session.id, "session id"),
		ip: text(session.ip, "ip"),
		user_agent: text(session.user_agent, "user_agent"),
		created_at: text(session.created_at, "created_at"),
		last_seen_at: text(session.last_seen_at, "last_seen_at"),
		expires_at: text(session.expires_at, "expires_at"),
		current: flag(session.current, "current"),
		signed_in_with: optionalText(session.signed_in_with, "signed_in_with"),
	};
}

function parseToken(value: unknown): TokenInfo {
	const token = object(value, "token");
	const workspaces = token.workspaces;
	return {
		id: text(token.id, "token id"),
		name: text(token.name, "token name"),
		prefix: text(token.prefix, "token prefix"),
		scopes: strings(token.scopes, "scopes"),
		workspaces:
			workspaces === null || workspaces === undefined ? null : strings(workspaces, "workspaces"),
		created_at: text(token.created_at, "created_at"),
		expires_at: text(token.expires_at, "expires_at"),
		last_used_at: optionalText(token.last_used_at, "last_used_at"),
	};
}

export interface ConfirmOptions {
	readonly password: boolean;
	readonly totp: boolean;
	readonly passkeys: readonly PasskeyInfo[];
	readonly passkey: unknown;
}

export async function getConfirmOptions(): Promise<ConfirmOptions> {
	const body = object(
		await request("/auth/account/confirm/options", { method: "POST", body: {} }),
		"confirmation options",
	);
	const passkey = body.passkey;
	return {
		password: flag(body.password, "password"),
		totp: flag(body.totp, "totp"),
		passkeys: list(body.passkeys, "passkeys").map(parsePasskey),
		passkey: passkey === null || passkey === undefined ? null : passkey,
	};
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

function parseAIProgram(value: unknown): AIProgramInfo {
	const body = object(value, "ai program");
	return {
		key: text(body.key, "ai program key"),
		name: text(body.name, "ai program name"),
		steps: list(body.steps, "ai program steps").map((item) => {
			const step = object(item, "ai program step");
			return {
				command: optionalText(step.command, "ai program step command"),
				text: optionalText(step.text, "ai program step text"),
			};
		}),
		note: optionalText(body.note, "ai program note"),
	};
}

function parseAISetup(value: unknown): AISetupInfo {
	const body = object(value, "ai setup");
	return {
		available: flag(body.available, "ai setup available"),
		text: text(body.text, "ai setup text"),
		address: text(body.address, "ai setup address"),
		workspace: text(body.workspace, "ai setup workspace"),
		hub: flag(body.hub, "ai setup hub"),
		check_operation: text(body.check_operation, "ai setup check operation"),
		programs: list(body.programs, "ai setup programs").map(parseAIProgram),
	};
}

export async function getAccount(): Promise<Account> {
	const body = object(await request("/auth/account"), "account");
	const totp = object(body.totp, "totp");
	return {
		user: parseUser(body.user),
		ai_setup: parseAISetup(body.ai_setup),
		memberships: list(body.memberships, "memberships").map((item) => {
			const membership = object(item, "membership");
			return {
				workspace: text(membership.workspace, "workspace"),
				role: text(membership.role, "role"),
			};
		}),
		passkeys: list(body.passkeys, "passkeys").map(parsePasskey),
		has_password: flag(body.has_password, "has_password"),
		recovery_codes_left: number(body.recovery_codes_left, "recovery_codes_left"),
		totp: {
			configured: flag(totp.configured, "totp configured"),
			confirmed: flag(totp.confirmed, "totp confirmed"),
		},
		sessions: list(body.sessions, "sessions").map(parseSession),
		tokens: list(body.tokens, "tokens").map(parseToken),
		reads: strings(body.reads, "reads"),
		manages: strings(body.manages, "manages"),
		signed_in_with: optionalText(body.signed_in_with, "signed_in_with"),
	};
}

export async function registerPasskeyOptions(user: string): Promise<unknown> {
	return object(
		await request("/auth/passkeys/register/options", { method: "POST", body: { user } }),
		"passkey options",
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
	const body = object(
		await request("/auth/account/password", {
			method: "POST",
			body: { new_password: newPassword },
		}),
		"password change",
	);
	return number(body.ended_sessions, "ended_sessions");
}

export async function startTotpSetup(): Promise<{
	secret: string;
	recovery_codes: readonly string[];
}> {
	const body = object(
		await request("/auth/account/totp/setup", {
			method: "POST",
			body: {},
		}),
		"second factor setup",
	);
	return {
		secret: text(body.secret, "secret"),
		recovery_codes: strings(body.recovery_codes, "recovery codes"),
	};
}

export async function confirmTotp(code: string): Promise<void> {
	await request("/auth/account/totp/confirm", { method: "POST", body: { code } });
}

export async function startAddPassword(): Promise<{ secret: string }> {
	const body = object(
		await request("/auth/account/password/setup", {
			method: "POST",
			body: {},
		}),
		"password setup",
	);
	return { secret: text(body.secret, "secret") };
}

export async function confirmAddPassword(
	password: string,
	code: string,
): Promise<readonly string[]> {
	const body = object(
		await request("/auth/account/password/confirm", {
			method: "POST",
			body: { password, code },
		}),
		"password confirmation",
	);
	return strings(body.recovery_codes, "recovery codes");
}

export async function endOtherSessions(): Promise<number> {
	const body = object(
		await request("/auth/account/sessions/sign-out-others", { method: "POST", body: {} }),
		"sign out others",
	);
	return number(body.ended_sessions, "ended_sessions");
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
	const body = object(
		await request("/auth/account/tokens", { method: "POST", body: input }),
		"token",
	);
	return {
		token: text(body.token, "token"),
		access_token: parseToken(body.access_token),
	};
}

export async function revokeToken(id: string): Promise<void> {
	await request(`/auth/account/tokens/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function removePasskey(credentialId: string): Promise<boolean> {
	const body = object(
		await request(`/auth/account/passkeys/${encodeURIComponent(credentialId)}`, {
			method: "DELETE",
		}),
		"passkey removal",
	);
	return flag(body.signed_out, "signed_out");
}

export async function renamePasskey(credentialId: string, name: string): Promise<void> {
	await request(`/auth/account/passkeys/${encodeURIComponent(credentialId)}`, {
		method: "PATCH",
		body: { name },
	});
}

export async function getOAuthGrants(): Promise<OAuthGrantInfo[]> {
	const body = object(await request("/auth/account/oauth/grants"), "connected programs");
	return list(body.grants, "grants").map((item) => {
		const grant = object(item, "connected program");
		return {
			id: text(grant.id, "program id"),
			client_name: text(grant.client_name, "program name"),
			workspace: text(grant.workspace, "workspace"),
			scopes: strings(grant.scopes, "scopes"),
			created_at: text(grant.created_at, "created_at"),
			last_used_at: optionalText(grant.last_used_at, "last_used_at"),
		};
	});
}

export async function revokeOAuthGrant(id: string): Promise<void> {
	await request(`/auth/account/oauth/grants/${encodeURIComponent(id)}`, { method: "DELETE" });
}

export async function getOAuthRequest(id: string): Promise<OAuthRequestInfo> {
	const body = object(
		await request(`/auth/oauth/requests/${encodeURIComponent(id)}`),
		"authorization request",
	);
	return {
		client_name: text(body.client_name, "program name"),
		redirect_host: text(body.redirect_host, "program host"),
		local: flag(body.local, "local"),
		workspaces: strings(body.workspaces, "workspaces"),
		scopes: strings(body.scopes, "scopes"),
		approved: flag(body.approved, "approved"),
		workspace: optionalText(body.workspace, "workspace"),
		refusal: optionalText(body.refusal, "refusal"),
	};
}

export interface OAuthAnswer {
	/** Where the program waits: a loopback address for a program on this computer. */
	readonly redirectTo: string;
	/** How many seconds the code in that address works (0 when the request was refused). */
	readonly expiresIn: number;
}

export async function answerOAuthRequest(
	id: string,
	input: { allow: boolean; workspace?: string; scopes?: readonly string[] },
): Promise<OAuthAnswer> {
	const body = object(
		await request(`/auth/oauth/requests/${encodeURIComponent(id)}`, {
			method: "POST",
			body: input,
		}),
		"authorization answer",
	);
	return {
		redirectTo: text(body.redirect_to, "redirect address"),
		expiresIn:
			body.expires_in === undefined ? 0 : count(body.expires_in, "how long the address works"),
	};
}

function count(value: unknown, what: string): number {
	if (typeof value !== "number" || !Number.isFinite(value) || value < 0) {
		throw new PeopleError(`udl gave an unexpected answer (${what})`);
	}
	return value;
}

export async function getDevicePage(code: string): Promise<DevicePageInfo> {
	const body = object(
		await request(`/auth/oauth/device?user_code=${encodeURIComponent(code)}`),
		"device sign-in",
	);
	return {
		client_name: text(body.client_name, "program name"),
		name: text(body.name, "device name"),
		scopes: strings(body.scopes, "scopes"),
		workspaces: strings(body.workspaces, "workspaces"),
	};
}

export async function answerDevice(
	code: string,
	input: { allow: boolean; workspace?: string; scopes?: readonly string[] },
): Promise<string> {
	const body = object(
		await request("/auth/oauth/device", {
			method: "POST",
			body: { user_code: code, ...input },
		}),
		"device answer",
	);
	return text(body.status, "status");
}

export interface DeviceSignInStart {
	readonly link: string;
	readonly code: string;
	readonly number: string;
	readonly expires_at: string;
	readonly url: string;
}

export interface DeviceSignInInspect {
	readonly browser: string;
	readonly address: string;
	readonly asked_at: string;
	readonly expires_at: string;
	readonly numbers: readonly string[] | null;
}

export type DeviceSignInState =
	| { readonly state: "pending" }
	| { readonly state: "signed_in"; readonly user: string }
	| { readonly state: "refused"; readonly message: string };

export async function startDeviceSignIn(): Promise<DeviceSignInStart> {
	const body = object(
		await request("/auth/device/start", { method: "POST", body: {} }),
		"device sign-in",
	);
	return {
		link: text(body.link, "link"),
		code: text(body.code, "code"),
		number: text(body.number, "number"),
		expires_at: text(body.expires_at, "expiry"),
		url: text(body.url, "link"),
	};
}

export async function deviceSignInStatus(): Promise<DeviceSignInState> {
	const body = object(
		await request("/auth/device/status", { method: "POST", body: {} }),
		"device sign-in state",
	);
	const state = text(body.state, "device sign-in state");
	if (state === "pending") {
		return { state: "pending" };
	}
	if (state === "signed_in") {
		return { state: "signed_in", user: text(body.user, "user") };
	}
	if (state === "refused") {
		return { state: "refused", message: text(body.message, "message") };
	}
	throw new PeopleError("udl gave an unexpected answer (device sign-in state)");
}

export async function inspectDeviceSignIn(given: {
	link?: string;
	code?: string;
}): Promise<DeviceSignInInspect> {
	const body = object(
		await request("/auth/device/inspect", { method: "POST", body: given }),
		"device sign-in",
	);
	const numbers = body.numbers;
	return {
		browser: text(body.browser, "browser"),
		address: text(body.address, "address"),
		asked_at: text(body.asked_at, "asked at"),
		expires_at: text(body.expires_at, "expiry"),
		numbers:
			numbers === null || numbers === undefined
				? null
				: list(numbers, "numbers").map((one) => text(one, "number")),
	};
}

export async function answerDeviceSignIn(given: {
	link?: string;
	code?: string;
	number?: string;
	allow: boolean;
}): Promise<boolean> {
	const body = object(
		await request("/auth/device/approve", { method: "POST", body: given }),
		"device sign-in answer",
	);
	return flag(body.approved, "approved");
}

export interface AccessNoticeInfo {
	readonly id: string;
	readonly what: string;
	readonly workspace: string | null;
	readonly by: string;
	readonly at: string;
	readonly seen: boolean;
}

export interface AccessNotices {
	readonly notices: readonly AccessNoticeInfo[];
	readonly unseen: number;
}

function parseAccessNotice(value: unknown): AccessNoticeInfo {
	const notice = object(value, "access notice");
	return {
		id: text(notice.id, "id"),
		what: text(notice.what, "what"),
		workspace: optionalText(notice.workspace, "workspace"),
		by: text(notice.by, "by"),
		at: text(notice.at, "at"),
		seen: flag(notice.seen, "seen"),
	};
}

export async function getAccessNotices(): Promise<AccessNotices> {
	const body = object(await request("/hub/notices"), "access notices");
	return {
		notices: list(body.notices, "notices").map(parseAccessNotice),
		unseen: number(body.unseen, "unseen"),
	};
}

export async function markAccessNoticesSeen(): Promise<{ marked: number; unseen: number }> {
	const body = object(
		await request("/hub/notices/seen", { method: "POST", body: {} }),
		"seen notices",
	);
	return { marked: number(body.marked, "marked"), unseen: number(body.unseen, "unseen") };
}
