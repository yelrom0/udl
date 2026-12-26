import { afterEach, describe, expect, it, vi } from "vitest";
import * as api from "./api";
import { PeopleError } from "./api";

function answer(status: number, body: unknown): Response {
	return new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});
}

function serve(status: number, body: unknown): void {
	vi.stubGlobal(
		"fetch",
		vi.fn(async () => answer(status, body)),
	);
}

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

const account = {
	ai_setup: {
		available: true,
		text: "You are connecting an AI program to udl.",
		address: "https://hub.example/w/default/mcp",
		workspace: "default",
		hub: true,
		check_operation: "get_me",
		programs: [
			{
				key: "claude-code",
				name: "Claude Code",
				steps: [
					{
						command: "claude mcp add --transport http udl https://hub.example/w/default/mcp",
						text: null,
					},
				],
				note: null,
			},
		],
	},
	user: {
		handle: "alice",
		display_name: "Alice",
		email: null,
		status: "active",
		hub_admin: false,
		default_workspace: null,
	},
	memberships: [{ workspace: "default", role: "member" }],
	passkeys: [
		{
			id: "p1",
			credential_id: "c1",
			name: "Laptop",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 0,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		},
	],
	has_password: true,
	recovery_codes_left: 8,
	totp: { configured: true, confirmed: true },
	sessions: [
		{
			id: "s1",
			ip: "127.0.0.1",
			user_agent: "Firefox",
			created_at: "2026-01-01T00:00:00Z",
			last_seen_at: "2026-01-01T01:00:00Z",
			expires_at: "2026-01-01T12:00:00Z",
			current: true,
		},
	],
	tokens: [
		{
			id: "t1",
			name: "Laptop",
			prefix: "udl_pat_12345678",
			scopes: ["read"],
			workspaces: null,
			created_at: "2026-01-01T00:00:00Z",
			expires_at: "2026-04-01T00:00:00Z",
			last_used_at: null,
		},
	],
	reads: ["downloads", "events"],
	manages: [],
};

describe("people API answers", () => {
	it("says when udl could not be reached", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => {
				throw new Error("offline");
			}),
		);
		await expect(api.getAccount()).rejects.toThrow(
			"udl could not be reached. Check that it is running, then try again.",
		);
	});

	it("reads a non-JSON error body as no message", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response("oops", { status: 500 })),
		);
		await expect(api.getAccount()).rejects.toThrow("udl answered 500 without a message.");

		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response("slow down", { status: 429 })),
		);
		await expect(api.getAccount()).rejects.toThrow("Too many attempts; try again later.");
	});

	it("carries the server's message, hint and retry time", async () => {
		serve(403, { detail: "No entry", hint: "Ask an admin", retry_after: 1.2 });
		await expect(api.getAccount()).rejects.toMatchObject({
			message: "No entry",
			hint: "Ask an admin",
			status: 403,
			retryAfter: 1.2,
		});

		serve(401, { message: "Just no", hint: "", retry_after: 0 });
		await expect(api.getAccount()).rejects.toMatchObject({
			message: "Just no",
			hint: "",
			retryAfter: 0,
		});

		serve(400, { detail: "Bad thing", hint: 42 });
		await expect(api.getAccount()).rejects.toMatchObject({ message: "Bad thing", hint: null });

		serve(400, { detail: 42 });
		await expect(api.getAccount()).rejects.toThrow("udl answered 400 without a message.");

		serve(400, ["not", "an", "object"]);
		await expect(api.getAccount()).rejects.toThrow("udl answered 400 without a message.");
	});

	it("describes errors as the server said them", () => {
		expect(api.said(new PeopleError("Nope"))).toBe("Nope");
		expect(api.said(new PeopleError("No entry", 403, 1.2, "does_not_exist", "Ask an admin"))).toBe(
			"No entry (Ask an admin) Try again in 2 seconds.",
		);
		expect(api.said("just text")).toBe("just text");
	});

	it("reads methods strictly and requires oauth", async () => {
		serve(200, { people: true, oauth: false });
		await expect(api.getMethods()).resolves.toEqual({ people: true, oauth: false });
		serve(200, { people: true });
		await expect(api.getMethods()).rejects.toThrow("udl gave an unexpected answer (oauth)");
	});

	it("sends GET without a body and POST with JSON and the CSRF header", async () => {
		const calls: Array<{
			method: string | undefined;
			body: string | undefined;
			headers: Record<string, string> | undefined;
		}> = [];
		vi.stubGlobal(
			"fetch",
			vi.fn(async (path: string, init?: RequestInit) => {
				calls.push({
					method: init?.method,
					body: typeof init?.body === "string" ? init.body : undefined,
					headers: init?.headers as Record<string, string>,
				});
				return answer(200, path === "/auth/account" ? account : { options: {} });
			}),
		);
		await api.getAccount();
		await api.passkeySignInOptions("");
		await api.passkeySignInOptions("alice");

		expect(calls[0]).toMatchObject({ method: "GET", headers: {} });
		expect(calls[0]?.body).toBeUndefined();
		expect(calls[1]?.body).toBe("{}");
		expect(calls[1]?.headers).toEqual({
			"Content-Type": "application/json",
			"X-UDL-CSRF": "1",
		});
		expect(calls[2]?.body).toBe('{"user":"alice"}');
	});
});

describe("reading what udl answers", () => {
	it("accepts an account with null email, null workspace and null workspaces", async () => {
		serve(200, account);
		const read = await api.getAccount();
		expect(read.user.email).toBeNull();
		expect(read.tokens[0]?.workspaces).toBeNull();

		serve(200, {
			...account,
			tokens: [
				{ ...account.tokens[0], workspaces: ["a", "b"] },
				{ ...account.tokens[0], workspaces: undefined },
			],
		});
		const withWorkspaces = await api.getAccount();
		expect(withWorkspaces.tokens[0]?.workspaces).toEqual(["a", "b"]);
		expect(withWorkspaces.tokens[1]?.workspaces).toBeNull();
	});

	it("refuses an answer that is not the shape it promises", async () => {
		const bad: Array<(value: Record<string, unknown>) => void> = [
			(value) => {
				value.user = null;
			},
			(value) => {
				(value.user as Record<string, unknown>).handle = 1;
			},
			(value) => {
				(value.user as Record<string, unknown>).email = 2;
			},
			(value) => {
				(value.user as Record<string, unknown>).hub_admin = "yes";
			},
			(value) => {
				(value.user as Record<string, unknown>).default_workspace = 3;
			},
			(value) => {
				value.memberships = null;
			},
			(value) => {
				value.memberships = [null];
			},
			(value) => {
				value.passkeys = null;
			},
			(value) => {
				value.passkeys = [{ id: 1 }];
			},
			(value) => {
				value.passkeys = [{ ...(account.passkeys[0] as object), transports: null }];
			},
			(value) => {
				value.passkeys = [{ ...(account.passkeys[0] as object), sign_count: "1" }];
			},
			(value) => {
				value.passkeys = [{ ...(account.passkeys[0] as object), last_used_at: 5 }];
			},
			(value) => {
				value.has_password = 1;
			},
			(value) => {
				value.recovery_codes_left = "8";
			},
			(value) => {
				value.totp = null;
			},
			(value) => {
				value.totp = { configured: 1, confirmed: true };
			},
			(value) => {
				value.sessions = null;
			},
			(value) => {
				value.sessions = [{ ...(account.sessions[0] as object), ip: 1 }];
			},
			(value) => {
				value.tokens = null;
			},
			(value) => {
				value.tokens = [{ ...(account.tokens[0] as object), id: 1 }];
			},
			(value) => {
				value.tokens = [{ ...(account.tokens[0] as object), scopes: [1] }];
			},
			(value) => {
				value.tokens = [{ ...(account.tokens[0] as object), workspaces: 5 }];
			},
		];
		for (const mutate of bad) {
			const copy = JSON.parse(JSON.stringify(account)) as Record<string, unknown>;
			mutate(copy);
			serve(200, copy);
			await expect(api.getAccount()).rejects.toThrow("udl gave an unexpected answer");
		}
	});

	it("refuses malformed invitation answers", async () => {
		serve(200, null);
		await expect(api.lookupInvite("t")).rejects.toThrow("unexpected answer (invite)");

		serve(200, { workspace: 1 });
		await expect(api.lookupInvite("t")).rejects.toThrow("unexpected answer (workspace)");

		serve(200, { secret: 1 });
		await expect(api.startPasswordInvite("t")).rejects.toThrow("unexpected answer (secret)");

		serve(200, { user: "bob", workspace: "w", role: "r", recovery_codes: [1] });
		await expect(
			api.acceptPasswordInvite({
				token: "t",
				handle: "bob",
				display_name: "Bob",
				password: "longenough",
				code: "123456",
			}),
		).rejects.toThrow("unexpected answer (recovery codes)");

		serve(200, { user: 1 });
		await expect(api.startPasskeyInvite("t", "bob", "Bob")).rejects.toThrow(
			"unexpected answer (user)",
		);

		serve(200, { challenge: "x" });
		expect(await api.passkeySignInOptions("alice")).toEqual({ challenge: "x" });
		expect(await api.registerPasskeyOptions("alice")).toEqual({ challenge: "x" });

		serve(200, { ended_sessions: "1" });
		await expect(api.changePassword("b")).rejects.toThrow("unexpected answer (ended_sessions)");

		serve(200, { secret: "s", recovery_codes: [1] });
		await expect(api.startTotpSetup()).rejects.toThrow("unexpected answer (recovery codes)");

		serve(200, { secret: 1 });
		await expect(api.startAddPassword()).rejects.toThrow("unexpected answer (secret)");

		serve(200, { recovery_codes: [1] });
		await expect(api.confirmAddPassword("longenough", "123456")).rejects.toThrow(
			"unexpected answer (recovery codes)",
		);

		serve(200, { ended_sessions: 2 });
		expect(await api.endOtherSessions()).toBe(2);

		serve(200, { token: "t", access_token: { ...account.tokens[0], id: 1 } });
		await expect(
			api.createToken({ name: "n", scopes: ["read"], workspaces: null, expires_at: null }),
		).rejects.toThrow("unexpected answer (token id)");

		serve(200, {});
		await expect(api.getOAuthGrants()).rejects.toThrow("unexpected answer (grants)");
	});
});

describe("sign-in reset answers", () => {
	it("sends each reset call and reads its answer", async () => {
		const calls: Array<{ path: string; body: string | undefined }> = [];
		vi.stubGlobal(
			"fetch",
			vi.fn(async (path: string, init?: RequestInit) => {
				calls.push({
					path,
					body: typeof init?.body === "string" ? init.body : undefined,
				});
				if (path === "/auth/reset/lookup") {
					return answer(200, {
						user: "alice",
						display_name: "Alice",
						expires_at: "2026-12-25T00:00:00Z",
					});
				}
				if (path === "/auth/reset/password/options") {
					return answer(200, { secret: "S", expires_at: "2026-12-24T00:10:00Z" });
				}
				if (path === "/auth/reset/password/accept") {
					return answer(200, { user: "alice", recovery_codes: ["a", "b"] });
				}
				if (path === "/auth/reset/passkey/options") {
					return answer(200, { user: "alice", options: { challenge: "c" } });
				}
				return answer(200, { user: "alice" });
			}),
		);
		await expect(api.lookupReset("t")).resolves.toEqual({
			user: "alice",
			display_name: "Alice",
			expires_at: "2026-12-25T00:00:00Z",
		});
		await expect(api.startPasswordReset("t")).resolves.toEqual({
			secret: "S",
			expires_at: "2026-12-24T00:10:00Z",
		});
		await expect(
			api.acceptPasswordReset({ token: "t", password: "longenough", code: "123456" }),
		).resolves.toEqual({ user: "alice", recovery_codes: ["a", "b"] });
		await expect(api.startPasskeyReset("t")).resolves.toEqual({
			user: "alice",
			options: { challenge: "c" },
		});
		await expect(api.finishPasskeyReset("t", { id: "c" })).resolves.toBeUndefined();
		expect(calls.map((call) => call.path)).toEqual([
			"/auth/reset/lookup",
			"/auth/reset/password/options",
			"/auth/reset/password/accept",
			"/auth/reset/passkey/options",
			"/auth/reset/passkey/verify",
		]);
		expect(calls[2]?.body).toBe('{"token":"t","password":"longenough","code":"123456"}');
	});

	it("refuses malformed reset answers", async () => {
		serve(200, { user: 1 });
		await expect(api.lookupReset("t")).rejects.toThrow("unexpected answer (user)");
		serve(200, { secret: 1 });
		await expect(api.startPasswordReset("t")).rejects.toThrow("unexpected answer (secret)");
		serve(200, { user: "alice", recovery_codes: [1] });
		await expect(
			api.acceptPasswordReset({ token: "t", password: "longenough", code: "123456" }),
		).rejects.toThrow("unexpected answer (recovery codes)");
		serve(200, { user: 1 });
		await expect(api.startPasskeyReset("t")).rejects.toThrow("unexpected answer (user)");
	});
});

describe("signing in with another device", () => {
	it("starts, checks, inspects and answers a device sign-in", async () => {
		const calls: Array<{ path: string; body: string | undefined }> = [];
		let statusCalls = 0;
		vi.stubGlobal(
			"fetch",
			vi.fn(async (path: string, init?: RequestInit) => {
				calls.push({
					path,
					body: typeof init?.body === "string" ? init.body : undefined,
				});
				if (path === "/auth/device/start") {
					return answer(200, {
						link: "link-123",
						code: "ABCD-EFGH",
						number: "42",
						expires_at: "2026-01-01T00:05:00Z",
						url: "https://hub.example/ui/another-device#link-123",
					});
				}
				if (path === "/auth/device/status") {
					statusCalls += 1;
					if (statusCalls === 1) {
						return answer(200, { state: "pending" });
					}
					if (statusCalls === 2) {
						return answer(200, {
							state: "refused",
							message: "The sign-in was refused on the other device.",
						});
					}
					return answer(200, { state: "signed_in", user: "alice" });
				}
				if (path === "/auth/device/inspect") {
					return answer(200, {
						browser: "Firefox on Linux",
						address: "203.0.113.9",
						asked_at: "2026-01-01T00:00:00Z",
						expires_at: "2026-01-01T00:05:00Z",
						numbers: ["42", "17", "83"],
					});
				}
				const body = JSON.parse(String(init?.body)) as { allow: boolean };
				return answer(200, { approved: body.allow });
			}),
		);
		await expect(api.startDeviceSignIn()).resolves.toEqual({
			link: "link-123",
			code: "ABCD-EFGH",
			number: "42",
			expires_at: "2026-01-01T00:05:00Z",
			url: "https://hub.example/ui/another-device#link-123",
		});
		await expect(api.deviceSignInStatus()).resolves.toEqual({ state: "pending" });
		await expect(api.deviceSignInStatus()).resolves.toEqual({
			state: "refused",
			message: "The sign-in was refused on the other device.",
		});
		await expect(api.deviceSignInStatus()).resolves.toEqual({
			state: "signed_in",
			user: "alice",
		});
		await expect(api.inspectDeviceSignIn({ code: "ABCD-EFGH" })).resolves.toEqual({
			browser: "Firefox on Linux",
			address: "203.0.113.9",
			asked_at: "2026-01-01T00:00:00Z",
			expires_at: "2026-01-01T00:05:00Z",
			numbers: ["42", "17", "83"],
		});
		await expect(
			api.answerDeviceSignIn({ link: "link-123", number: "42", allow: true }),
		).resolves.toBe(true);
		await expect(api.answerDeviceSignIn({ code: "ABCD-EFGH", allow: false })).resolves.toBe(false);
		expect(calls.map((call) => call.path)).toEqual([
			"/auth/device/start",
			"/auth/device/status",
			"/auth/device/status",
			"/auth/device/status",
			"/auth/device/inspect",
			"/auth/device/approve",
			"/auth/device/approve",
		]);
		expect(calls[1]?.body).toBe("{}");
		expect(calls[4]?.body).toBe('{"code":"ABCD-EFGH"}');
		expect(calls[5]?.body).toBe('{"link":"link-123","number":"42","allow":true}');
		expect(calls[6]?.body).toBe('{"code":"ABCD-EFGH","allow":false}');
	});

	it("refuses malformed device sign-in answers", async () => {
		serve(200, { link: 1 });
		await expect(api.startDeviceSignIn()).rejects.toThrow("unexpected answer (link)");
		serve(200, { state: "weird" });
		await expect(api.deviceSignInStatus()).rejects.toThrow(
			"unexpected answer (device sign-in state)",
		);
		serve(200, { state: "signed_in", user: 5 });
		await expect(api.deviceSignInStatus()).rejects.toThrow("unexpected answer (user)");
		serve(200, { state: "refused", message: 5 });
		await expect(api.deviceSignInStatus()).rejects.toThrow("unexpected answer (message)");
		serve(200, { browser: 1 });
		await expect(api.inspectDeviceSignIn({ link: "t" })).rejects.toThrow(
			"unexpected answer (browser)",
		);
		serve(200, { approved: "yes" });
		await expect(api.answerDeviceSignIn({ link: "t", allow: true })).rejects.toThrow(
			"unexpected answer (approved)",
		);
	});
});
