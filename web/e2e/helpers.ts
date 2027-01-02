import { createHash, createHmac, randomBytes } from "node:crypto";
import { expect, type Locator, type Page, type Playwright, type Response } from "@playwright/test";

/** The API key `tests/support/e2e.py` gives the server (its `API_KEY`). */
export const API_KEY = "e2e-key";

/** Where `auth.setup.ts` puts the signed-in browser's cookie. */
export const SIGNED_IN = "playwright/.auth/user.json";

/** No session at all (a browser that has not signed in). */
export const SIGNED_OUT = { cookies: [], origins: [] };

/** Sign in the way a user does: the key, behind "Use the API key instead" on the login page. */
export async function signIn(page: Page): Promise<void> {
	await page.goto("/ui/login");
	await page.getByRole("button", { name: "Use the API key instead" }).click();
	await page.getByLabel("API key").fill(API_KEY);
	await page.getByRole("button", { name: "Sign in" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Dashboard" })).toBeVisible();
}

/** The workspace-free addresses: sign-in, invitation, reset, pairing, authorize and device. */
const WORKSPACE_FREE = ["/login", "/invite", "/reset", "/pair", "/authorize", "/device"];

/** A page's address in `workspace`, so the shell does not have to redirect a plain `/ui/...`
 * address first. Workspace-free paths and addresses already under `/ui/w/<name>/` are left as
 * they are; an absolute URL keeps its origin. */
export function workspaceUrl(path: string, workspace = "default"): string {
	const absolute = /^https?:\/\//.test(path);
	const parsed = absolute ? new URL(path) : null;
	const pathname = parsed?.pathname ?? path;
	const rest = pathname.startsWith("/ui") ? pathname.slice(3) || "/" : pathname;
	const free = WORKSPACE_FREE.some((one) => rest === one || rest.startsWith(`${one}/`));
	const next =
		rest === "/ui" || !pathname.startsWith("/ui")
			? pathname
			: /^\/ui\/w\//.test(pathname) || free
				? pathname
				: `/ui/w/${encodeURIComponent(workspace)}${rest.startsWith("/") ? rest : `/${rest}`}`;
	if (parsed !== null) {
		parsed.pathname = next;
		return parsed.href;
	}
	return `${next}${path.slice(pathname.length)}`;
}

/** Open a page directly in its workspace (the workspace is in the address, no redirect). */
export async function gotoWorkspace(
	page: Page,
	path: string,
	workspace = "default",
): Promise<Response | null> {
	return page.goto(workspaceUrl(path, workspace));
}

/** What the inbox answers that the nav's and the bell's tests count. */
export type InboxAnswer = {
	questions?: { key?: string; state: string }[];
	actions?: { when: string }[];
	merge?: { ready?: unknown[] };
};

/** The inbox answer for the page the browser is on, asked by the test itself so that it can
 * never read the answer of the page it just left. */
export async function inbox(page: Page): Promise<InboxAnswer> {
	const response = await page.request.post("/plugins/orch/inbox", {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: {},
	});
	expect(response.ok(), `inbox answered ${response.status()}: ${await response.text()}`).toBe(true);
	return (await response.json()) as InboxAnswer;
}

/** A held inbox: `held` resolves once a request is held, and `release` lets it go on. */
export type HeldInbox = { held: Promise<void>; release: () => void };

/** Holds every inbox answer the browser asks for until `release` is called (after the test has
 * read the new page's own answer), so that a test which waits for the page it left cannot pass
 * on the old page's answer. `held` resolves once a request has been held. */
export async function holdInbox(page: Page): Promise<HeldInbox> {
	let release = () => {};
	const released = new Promise<void>((resolve) => {
		release = resolve;
	});
	let markHeld = () => {};
	const held = new Promise<void>((resolve) => {
		markHeld = resolve;
	});
	let first = true;
	await page.route("**/plugins/orch/inbox", async (route) => {
		if (first) {
			first = false;
			markHeld();
		}
		await released;
		await route.continue().catch(() => {});
	});
	return { held, release };
}

// ---------------------------------------------------------------------------------------------
// A hub, invitations, passkeys, TOTP and OAuth (shared by people.spec.ts, oauth.spec.ts and
// phase32.spec.ts)
// ---------------------------------------------------------------------------------------------

/** The hub harness's address and its control API, from the environment Playwright gave the run. */
export function hub(): { url: string; controls: string } {
	const port = process.env.UDL_E2E_HUB_PORT;
	const controls = process.env.UDL_E2E_HUB_CONTROLS;
	if (port === undefined || controls === undefined) {
		throw new Error("the harness did not say where the hub is");
	}
	return { url: `http://localhost:${port}`, controls: `http://127.0.0.1:${controls}` };
}

/** Clear every session's `confirmed_at` in the hub, as the clock would after ten minutes (32.27). */
export async function unconfirmSessions(): Promise<void> {
	const { controls } = hub();
	const answered = await fetch(`${controls}/unconfirm`, { method: "POST" });
	expect(answered.status).toBe(204);
}

/** A software passkey authenticator on the page, for passkey sign-up and sign-in. */
export async function addVirtualAuthenticator(page: Page, transport = "internal"): Promise<void> {
	const cdp = await page.context().newCDPSession(page);
	await cdp.send("WebAuthn.enable");
	await cdp.send("WebAuthn.addVirtualAuthenticator", {
		options: {
			protocol: "ctap2",
			transport,
			hasResidentKey: true,
			hasUserVerification: true,
			isUserVerified: true,
			automaticPresenceSimulation: true,
		},
	});
}

/** A short unique suffix for handles and emails, so runs never meet in the hub's database. */
export function unique(prefix: string): string {
	return `${prefix}${Date.now().toString(36)}${Math.floor(Math.random() * 1_000_000).toString(36)}`;
}

function base32(secret: string): Buffer {
	const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567";
	let bits = 0;
	let value = 0;
	const bytes: number[] = [];
	for (const character of secret.toUpperCase().replace(/=+$/, "")) {
		const index = alphabet.indexOf(character);
		if (index < 0) {
			throw new Error("the secret is not base32");
		}
		value = (value << 5) | index;
		bits += 5;
		if (bits >= 8) {
			bytes.push((value >>> (bits - 8)) & 0xff);
			bits -= 8;
		}
	}
	return Buffer.from(bytes);
}

/** A six-digit code for a password invitation's authenticator secret. */
export function totp(secret: string, at = Date.now()): string {
	const counter = Buffer.alloc(8);
	counter.writeBigUInt64BE(BigInt(Math.floor(at / 1000 / 30)));
	const digest = createHmac("sha1", base32(secret)).update(counter).digest();
	const offset = (digest[digest.length - 1] ?? 0) & 0x0f;
	const value =
		(((digest[offset] ?? 0) & 0x7f) << 24) |
		((digest[offset + 1] ?? 0) << 16) |
		((digest[offset + 2] ?? 0) << 8) |
		(digest[offset + 3] ?? 0);
	return String(value % 1_000_000).padStart(6, "0");
}

/** Make an invitation with the hub owner's key, for the tests' setup (not the generated page). */
export async function makeInvite(
	email: string,
	options: { role?: string; hubAdmin?: boolean; workspace?: string } = {},
): Promise<{ token: string; link: string }> {
	const { url } = hub();
	const answer = await fetch(`${url}/hub/invites`, {
		method: "POST",
		headers: { "Content-Type": "application/json", "X-API-Key": API_KEY },
		body: JSON.stringify({
			email,
			workspace: options.workspace ?? "default",
			role: options.role ?? "member",
			...(options.hubAdmin === true ? { hub_admin: true } : {}),
		}),
	});
	const text = await answer.text();
	expect(answer.status, text).toBe(201);
	const made = JSON.parse(text) as { link: string };
	const token = made.link.split("#")[1];
	if (token === undefined) {
		throw new Error("the invitation link has no token");
	}
	return { token, link: made.link };
}

/** Accept a password invitation and sign in, returning the recovery codes. */
export async function acceptPasswordInvite(
	page: Page,
	handle: string,
	password: string,
	options: { name?: string; role?: string; hubAdmin?: boolean } = {},
): Promise<string[]> {
	const { url } = hub();
	const { token } = await makeInvite(`${handle}@example.com`, {
		role: options.role ?? "member",
		hubAdmin: options.hubAdmin ?? false,
	});
	await page.goto(`${url}/ui/invite#${token}`);
	await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
	await page.getByLabel("Handle").fill(handle);
	await page.getByLabel("Name").fill(options.name ?? "Olga");
	await page.getByRole("button", { name: "Use a password and authenticator app" }).click();
	await expect(page.getByRole("img", { name: /QR code for/ })).toBeVisible();
	const secret = ((await page.locator("code").first().textContent()) ?? "").trim();
	expect(secret).not.toBe("");
	await page.getByLabel("Password").fill(password);
	await page.getByLabel("Code from your authenticator app").fill(totp(secret));
	await page.getByRole("button", { name: "Create account" }).click();
	await expect(page.getByRole("heading", { name: "You're in" })).toBeVisible();
	const list = page.getByRole("list", { name: "Recovery codes" });
	await expect(list).toBeVisible();
	await expect(page.getByRole("button", { name: "Copy" })).toBeVisible();
	await expect(page.getByRole("button", { name: "Download" })).toBeVisible();
	const codes = await list.getByRole("listitem").allTextContents();
	expect(codes.length).toBeGreaterThan(0);
	await page.getByRole("button", { name: "I've saved my recovery codes" }).click();
	await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
	return codes;
}

/** Seed an orch project in a workspace and, when `user` is given, that person's viewer role. */
export async function seedProject(
	page: Page,
	url: string,
	workspace: string,
	project: string,
	feature: string,
	featureTitle: string,
	taskTitle: string,
	user?: string,
): Promise<void> {
	const controls = hub().controls;
	const made = await fetch(`${controls}/project`, {
		method: "POST",
		headers: { "Content-Type": "application/json" },
		body: JSON.stringify({
			workspace,
			name: project,
			title: project,
			...(user === undefined ? {} : { user, role: "viewer" }),
		}),
	});
	expect(made.status, await made.text()).toBe(200);
	const key = { "X-API-Key": API_KEY, "X-UDL-Workspace": workspace };
	const featureAnswer = await page.request.post(`${url}/plugins/orch/set_feature`, {
		headers: key,
		data: { project, key: feature, title: featureTitle },
	});
	expect(featureAnswer.ok(), await featureAnswer.text()).toBe(true);
	const taskAnswer = await page.request.post(`${url}/plugins/orch/set_task`, {
		headers: key,
		data: { project, key: `${feature}.1`, feature, title: taskTitle },
	});
	expect(taskAnswer.ok(), await taskAnswer.text()).toBe(true);
}

/** Sign out from the account page's button. */
export async function signOut(page: Page): Promise<void> {
	await page.getByRole("button", { name: "Sign out" }).click();
	await expect(page.getByLabel("Handle or email")).toBeVisible();
}

/** One section of the account page, by its heading. */
export function section(page: Page, title: string) {
	return page.locator("section").filter({ has: page.getByRole("heading", { name: title }) });
}

/** The MCP request headers a client sends (JSON or an event stream back). */
export const MCP_HEADERS = { Accept: "application/json, text/event-stream" };

/** An MCP initialize request for `/w/default/mcp`. */
export const INITIALIZE = {
	jsonrpc: "2.0",
	id: 1,
	method: "initialize",
	params: {
		protocolVersion: "2025-06-18",
		capabilities: {},
		clientInfo: { name: "e2e", version: "1" },
	},
};

/** Register an OAuth client for `/w/default/mcp` and return its client id. */
export async function registerClient(
	playwright: Playwright,
	url: string,
	options: { endpoint?: string; name?: string; redirectUri?: string } = {},
): Promise<string> {
	const context = await playwright.request.newContext({ baseURL: url, maxRedirects: 0 });
	try {
		const answer = await context.post(options.endpoint ?? "/oauth/register", {
			data: {
				client_name: options.name ?? "Test app",
				redirect_uris: [options.redirectUri ?? `${url}/ui/account`],
				token_endpoint_auth_method: "none",
			},
		});
		const text = await answer.text();
		expect(answer.status(), text).toBe(201);
		return (JSON.parse(text) as { client_id: string }).client_id;
	} finally {
		await context.dispose();
	}
}

/** Start an authorization code + PKCE request; return the consent page's request id and verifier. */
export async function startAuthorization(
	playwright: Playwright,
	url: string,
	clientId: string,
	state: string,
	options: { endpoint?: string; redirectUri?: string } = {},
): Promise<{ requestId: string; verifier: string }> {
	const context = await playwright.request.newContext({ baseURL: url, maxRedirects: 0 });
	try {
		const verifier = randomBytes(48).toString("base64url");
		const challenge = createHash("sha256").update(verifier).digest("base64url");
		const start = await context.get(options.endpoint ?? "/oauth/authorize", {
			params: {
				response_type: "code",
				client_id: clientId,
				redirect_uri: options.redirectUri ?? `${url}/ui/account`,
				state,
				code_challenge: challenge,
				code_challenge_method: "S256",
				resource: `${url}/w/default/mcp`,
				scope: "read write",
			},
		});
		expect(start.status()).toBe(302);
		const location = start.headers().location ?? "";
		expect(location.startsWith("/ui/authorize#")).toBe(true);
		return { requestId: location.split("#")[1] ?? "", verifier };
	} finally {
		await context.dispose();
	}
}

/** Initialize an MCP session with a bearer token; return its status and session id (if any). */
export async function mcpInitialize(
	playwright: Playwright,
	url: string,
	token: string,
): Promise<{ status: number; session: string | null }> {
	const context = await playwright.request.newContext({ baseURL: url });
	try {
		const answer = await context.post("/w/default/mcp", {
			headers: { ...MCP_HEADERS, Authorization: `Bearer ${token}` },
			data: INITIALIZE,
		});
		return { status: answer.status(), session: answer.headers()["mcp-session-id"] ?? null };
	} finally {
		await context.dispose();
	}
}

/** Choose what a chat is started with, in `scope`'s model picker: the first that has `words`. */
export async function pickModel(scope: Locator, words: string): Promise<void> {
	await scope.getByRole("button", { name: /^Model: / }).click();
	await scope.getByRole("combobox", { name: "Search the models" }).fill(words);
	await scope.getByRole("option").first().click();
	await expect(scope.getByRole("listbox", { name: "Models" })).toBeHidden();
}

/** Choose the program of a new chat in `form`, and the folder it works in. */
export async function pickProgram(form: Locator, words: string, folder: string): Promise<void> {
	await pickModel(form, words);
	await form.getByRole("button", { name: "Choose a folder" }).click();
	await form.getByLabel("Folder").fill(folder);
}
