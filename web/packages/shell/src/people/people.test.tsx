import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { forgetGeneratedLoads, loadGeneratedOnce } from "../generated/load";
import type { GeneratedOperation, GeneratedPlugin, GeneratedUI } from "../generated/spec";
import { publishChange, publishChangeReload } from "../plugins/changes";
import { forgetPluginsList } from "../plugins/list";
import { onNavigate, routerNavigation } from "../plugins/navigation";
import { registerGenerated, registerPlugins, shellRegistry } from "../plugins/shell";
import { BASE } from "../router";
import { routeTree } from "../routeTree.gen";
import { answerConfirmation, confirmations } from "../stores/confirmation";
import { setGenerated } from "../stores/generated";
import { clear } from "../stores/live";
import { plugins, setPlugins, type UIPluginInfo } from "../stores/plugins";
import { preferences } from "../stores/preferences";
import { session } from "../stores/session";
import { QuietEventSource, startFakingMatchMedia, stopFakingMatchMedia } from "../test-setup";
import type { Account } from "./api";
import { nextPath, safeNext } from "./goOn";
import { landing } from "./landing";
import { scopeLabel, scopesInWords } from "./oauth";
import { resetPeopleForTests, usePeople } from "./store";
import { tokenExpiresAt, tokenMaxDate, tokenMinDate } from "./tokenDates";
import { totpAddress } from "./totp";

function answer(status: number, body: unknown): Response {
	return new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});
}

const EMPTY = { sites: [], downloads: [] };

function pathOf(input: RequestInfo | URL): string {
	const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
	return new URL(url, "http://localhost").pathname;
}

interface Call {
	readonly method: string;
	readonly path: string;
	readonly query: URLSearchParams;
	readonly body: unknown;
}

function serve(handler: (call: Call) => Response | Promise<Response>): Call[] {
	const calls: Call[] = [];
	vi.stubGlobal(
		"fetch",
		vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			const method = (init?.method ?? "GET").toUpperCase();
			const path = pathOf(input);
			const query = new URL(
				typeof input === "string" ? input : input instanceof URL ? input.href : input.url,
				"http://localhost",
			).searchParams;
			let body: unknown = null;
			if (typeof init?.body === "string") {
				try {
					body = JSON.parse(init.body);
				} catch {
					body = init.body;
				}
			}
			const call = { method, path, query, body };
			calls.push(call);
			return handler(call);
		}),
	);
	return calls;
}

function draw(path: string) {
	const router = createRouter({
		routeTree,
		basepath: "/ui",
		history: createMemoryHistory({ initialEntries: [path] }),
	});
	onNavigate(routerNavigation(router.history, BASE));
	render(<RouterProvider router={router} />);
	return router;
}

function account(overrides: Partial<Account> = {}): Account {
	return {
		ai_setup: {
			available: true,
			text: "You are connecting an AI program to udl.\n\nThis udl's address: https://hub.example/w/default/mcp\n\nTo check that the connection works, call the `get_me` tool.\n\n- Claude Code: `claude mcp add --transport http udl https://hub.example/w/default/mcp`; then `claude mcp login udl`",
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
						{ command: "claude mcp login udl", text: null },
					],
					note: "Sign in when Claude Code asks.",
				},
				{
					key: "codex",
					name: "Codex",
					steps: [
						{ command: "codex mcp add udl --url https://hub.example/w/default/mcp", text: null },
						{ command: "codex mcp login udl", text: null },
					],
					note: "Sign in through the browser when Codex asks.",
				},
			],
		},
		user: {
			handle: "alice",
			display_name: "Alice",
			email: "alice@example.com",
			status: "active",
			hub_admin: false,
			default_workspace: "default",
		},
		memberships: [{ workspace: "default", role: "member" }],
		passkeys: [],
		has_password: true,
		recovery_codes_left: 8,
		totp: { configured: true, confirmed: true },
		sessions: [
			{
				id: "s1",
				ip: "127.0.0.1",
				user_agent: "Firefox on Linux",
				created_at: "2026-01-01T00:00:00Z",
				last_seen_at: "2026-01-01T01:00:00Z",
				expires_at: "2026-01-01T12:00:00Z",
				current: true,
				signed_in_with: null,
			},
		],
		tokens: [],
		reads: [
			"downloads",
			"events",
			"automations",
			"accounts",
			"ai",
			"hosts",
			"settings",
			"people",
			"orch",
		],
		manages: [],
		signed_in_with: null,
		...overrides,
	};
}

const originalCredentials = navigator.credentials;

function fakePasskeys() {
	class FakePublicKeyCredential {
		static parseCreationOptionsFromJSON = (options: unknown) => options;
		static parseRequestOptionsFromJSON = (options: unknown) => options;

		toJSON() {
			return { id: "cred-1", type: "public-key" };
		}
	}
	const create = vi.fn(async () => new FakePublicKeyCredential());
	const get = vi.fn(async () => new FakePublicKeyCredential());
	vi.stubGlobal("PublicKeyCredential", FakePublicKeyCredential);
	Object.defineProperty(navigator, "credentials", {
		value: { create, get },
		configurable: true,
	});
	return { create, get };
}

function noPasskeys() {
	vi.stubGlobal("PublicKeyCredential", undefined);
	Object.defineProperty(navigator, "credentials", { value: undefined, configurable: true });
}

beforeEach(() => {
	confirmations.setState({ asked: [] });
	startFakingMatchMedia();
	window.history.replaceState({}, "", "/");
	session.setState({ state: "unknown" });
	resetPeopleForTests();
	preferences.getState().clear();
	clear();
	localStorage.clear();
	sessionStorage.clear();
	registerPlugins([]);
	setGenerated(null, null);
	plugins.setState({ counts: {}, loaded: true, manifests: [], problems: [], errors: [] });
	forgetPluginsList();
	forgetGeneratedLoads();
	shellRegistry.nav.length = 0;
});

afterEach(() => {
	stopFakingMatchMedia();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	Object.defineProperty(navigator, "credentials", {
		value: originalCredentials,
		configurable: true,
	});
	delete document.documentElement.dataset.theme;
});

describe("the people store", () => {
	it("learns a hub has people and who the browser is", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ user: { ...account().user, hub_admin: true } }));
			}
			return answer(200, EMPTY);
		});

		expect(await usePeople.getState().loadMethods()).toBe(true);
		expect(await usePeople.getState().identify()).toBe("person");
		expect(usePeople.getState().hubAdmin).toBe(true);
	});

	it("treats a hub's 401 on the account as the API key", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			return answer(401, { message: "Sign in required" });
		});

		expect(await usePeople.getState().loadMethods()).toBe(true);
		expect(await usePeople.getState().identify()).toBe("key");
		expect(usePeople.getState().viewer).toBe("key");
	});

	it("treats a standalone udl as no people", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: false, oauth: false });
			}
			return answer(401, { message: "no" });
		});
		expect(await usePeople.getState().loadMethods()).toBe(false);
		expect(await usePeople.getState().identify()).toBe("key");
	});

	it("does not treat a failed methods call as no people, and asks again", async () => {
		let failing = true;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return failing
					? answer(503, { message: "The database is away" })
					: answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			return answer(401, { message: "no" });
		});
		expect(await usePeople.getState().loadMethods()).toBe(false);
		expect(usePeople.getState().available).toBeNull();
		expect(usePeople.getState().methodsError).toBe("The database is away");
		expect(await usePeople.getState().identify()).toBe("unknown");
		expect(usePeople.getState().viewer).toBe("unknown");
		expect(usePeople.getState().identifyError).toBe("The database is away");
		failing = false;
		expect(await usePeople.getState().identify()).toBe("person");
		expect(calls.filter((call) => call.path === "/auth/methods")).toHaveLength(3);
	});

	it("uses a cached methods answer", async () => {
		const calls = serve(() => answer(200, { people: true, oauth: true }));
		await usePeople.getState().loadMethods();
		await usePeople.getState().loadMethods();
		expect(calls).toHaveLength(1);
	});

	it("does not remember a failed methods request, so the next look asks again", async () => {
		let count = 0;
		const calls = serve(() => {
			count += 1;
			return count === 1
				? answer(503, { message: "down" })
				: answer(200, { people: true, oauth: true });
		});
		expect(await usePeople.getState().loadMethods()).toBe(false);
		expect(usePeople.getState().available).toBeNull();
		expect(await usePeople.getState().loadMethods()).toBe(true);
		expect(usePeople.getState().available).toBe(true);
		expect(calls).toHaveLength(2);
	});
});

describe("signing in to a hub", () => {
	it("asks for handle, password and code, and keeps owner pairing behind its button", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/login");

		expect(await screen.findByLabelText("Handle or email")).toBeTruthy();
		const heading = screen.getByRole("heading", { level: 1, name: "udl" });
		expect(heading.querySelector('svg[role="img"][aria-label="udl"]')).not.toBeNull();
		expect(heading.textContent?.trim()).toBe("");
		expect(screen.getByLabelText("Password")).toBeTruthy();
		expect(screen.getByLabelText("Code or recovery code")).toBeTruthy();
		expect(screen.getByRole("button", { name: "Use a passkey" })).toBeTruthy();
		expect(screen.queryByText("udl web open")).toBeNull();
		expect(screen.queryByLabelText("API key")).toBeNull();

		fireEvent.click(screen.getByRole("button", { name: "Sign in as the hub's owner" }));
		const owner = screen.getByRole("heading", { level: 1, name: "udl" });
		expect(owner.querySelector('svg[role="img"][aria-label="udl"]')).not.toBeNull();
		expect(owner.textContent?.trim()).toBe("");
		expect(screen.getByText("udl web open")).toBeTruthy();
		expect(screen.getByLabelText("API key")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Back to signing in" }));
		expect(screen.getByLabelText("Handle or email")).toBeTruthy();
	});

	it("shows Try again, not the pairing page, when /auth/methods fails", async () => {
		let count = 0;
		serve((call) => {
			if (call.path === "/auth/methods") {
				count += 1;
				return count === 1
					? answer(503, { message: "The database is away" })
					: answer(200, { people: true, oauth: true });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/login");
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "The database is away");
		const heading = screen.getByRole("heading", { level: 1, name: "udl" });
		expect(heading.querySelector('svg[role="img"][aria-label="udl"]')).not.toBeNull();
		expect(screen.queryByText(/isn't paired/)).toBeNull();
		expect(screen.queryByLabelText("API key")).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Try again" }));
		expect(await screen.findByLabelText("Handle or email")).toBeTruthy();
	});

	it("signs a person in with password and code, landing on the dashboard", async () => {
		let signedIn = false;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/login");

		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: " alice " },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/sign-in")?.body).toEqual({
			user: "alice",
			password: "correct horse",
			code: "123456",
		});
		expect(session.getState().state).toBe("signed-in");
	});

	it("lands on the chosen start page after a password sign-in", async () => {
		let signedIn = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/session/preferences" && call.method === "GET") {
				return answer(200, { start_page: { to: "/downloads" } });
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/login");

		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		expect(await screen.findByRole("heading", { level: 1, name: "Downloads" })).toBeTruthy();
	});

	it("lands on the chosen start page after a passkey sign-in", async () => {
		const keys = fakePasskeys();
		let signedIn = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/passkeys/sign-in/options") {
				return answer(200, { challenge: "x" });
			}
			if (call.path === "/auth/passkeys/sign-in/verify") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/session/preferences" && call.method === "GET") {
				return answer(200, { start_page: { to: "/downloads" } });
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/login");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey" }));

		expect(await screen.findByRole("heading", { level: 1, name: "Downloads" })).toBeTruthy();
		expect(keys.get).toHaveBeenCalled();
	});

	it("lands a guest without the dashboard on their first readable page", async () => {
		let signedIn = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "gina" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["events"] }));
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		const router = draw("/ui/login");

		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "gina" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		await waitFor(() => expect(router.state.location.pathname.endsWith("/events")).toBe(true));
		expect(await screen.findByRole("heading", { level: 1, name: "Events" })).toBeTruthy();
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("lands a guest with no readable pages on their account", async () => {
		let signedIn = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "gina" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: [] }));
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		const router = draw("/ui/login");

		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "gina" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		await waitFor(() => expect(router.state.location.pathname.endsWith("/account")).toBe(true));
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("goes to the account when the plugin list has not loaded and only plugin pages are readable", async () => {
		let signedIn = false;
		plugins.setState({ loaded: false });
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "gina" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["orch"] }));
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		const router = draw("/ui/login");

		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "gina" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		await waitFor(() => expect(router.state.location.pathname.endsWith("/account")).toBe(true));
	});

	it("sends a signed-in guest from /login to their first readable page", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["events"] }));
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		const router = draw("/ui/login");

		await waitFor(() => expect(router.state.location.pathname.endsWith("/events")).toBe(true));
		expect(await screen.findByRole("heading", { level: 1, name: "Events" })).toBeTruthy();
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("sends a signed-in guest with no readable pages from /login to Account", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: [] }));
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		const router = draw("/ui/login");

		await waitFor(() => expect(router.state.location.pathname.endsWith("/account")).toBe(true));
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("waits for the plugin list before landing a signed-in guest on a plugin's page", async () => {
		let release: () => void = () => {};
		const gate = new Promise<void>((resolve) => {
			release = resolve;
		});
		const orch: UIPluginInfo = {
			name: "orch",
			version: "0.1.0",
			base_url: "/ui/plugins/orch/",
			entry_url: "/ui/plugins/orch/index.js",
			styles: [],
			isolation: "none",
			contributes: { nav: [{ title: "Board", route: "board" }] },
			plugin: "orch",
		};
		const calls = serve(async (call) => {
			if (call.path === "/ui/plugins.json") {
				await gate;
				return answer(200, { plugins: [orch], problems: [] });
			}
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["orch"] }));
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		const router = draw("/ui/login");

		await waitFor(() => expect(calls.some((call) => call.path === "/ui/plugins.json")).toBe(true));
		expect(router.state.location.pathname.endsWith("/p/orch/board")).toBe(false);
		release();
		await waitFor(() =>
			expect(router.state.location.pathname.endsWith("/p/orch/board")).toBe(true),
		);
		expect(calls.filter((call) => call.path === "/ui/plugins.json")).toHaveLength(1);
	});

	it("goes on with the shell's own pages when the plugin list cannot be loaded", async () => {
		serve((call) => {
			if (call.path === "/ui/plugins.json") {
				return answer(500, { message: "down" });
			}
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["events"] }));
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		const router = draw("/ui/login");

		await waitFor(() => expect(router.state.location.pathname.endsWith("/events")).toBe(true));
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("sends a signed-in guest from /login to a readable plugin page", async () => {
		const orch: UIPluginInfo = {
			name: "orch",
			version: "0.1.0",
			base_url: "/ui/plugins/orch/",
			entry_url: "/ui/plugins/orch/index.js",
			styles: [],
			isolation: "none",
			contributes: { nav: [{ title: "Board", route: "board" }] },
			plugin: "orch",
		};
		serve((call) => {
			if (call.path === "/ui/plugins.json") {
				return answer(200, { plugins: [orch], problems: [] });
			}
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["orch"] }));
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		const router = draw("/ui/login");

		await waitFor(() =>
			expect(router.state.location.pathname.endsWith("/p/orch/board")).toBe(true),
		);
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("shows the server's refusal and when to try again", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/sign-in") {
				return answer(429, {
					detail: "Too many sign-in attempts",
					hint: "Wait a while.",
					retry_after: 90,
				});
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/login");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "wrong" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "000000" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"Too many sign-in attempts (Wait a while.) Try again in 90 seconds.",
		);
		expect(session.getState().state).toBe("signed-out");
	});

	it("shows no alert when a sign-in confirmation is cancelled", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/sign-in") {
				return answer(403, { code: "confirmation_required", message: "Confirm it's you first" });
			}
			if (call.path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: true, passkeys: [], passkey: null });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/login");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "secret" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "000000" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(1));
		answerConfirmation(false);
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(0));
		await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
	});

	it("signs in with a passkey", async () => {
		const keys = fakePasskeys();
		let signedIn = false;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/passkeys/sign-in/options") {
				return answer(200, { challenge: "x" });
			}
			if (call.path === "/auth/passkeys/sign-in/verify") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/login");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey" }));

		expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
		expect(keys.get).toHaveBeenCalled();
		expect(calls.find((call) => call.path === "/auth/passkeys/sign-in/verify")?.body).toEqual({
			credential: { id: "cred-1", type: "public-key" },
		});
	});

	it("says a cancelled passkey sign-in was cancelled", async () => {
		fakePasskeys();
		Object.defineProperty(navigator, "credentials", {
			value: {
				get: vi.fn(async () => {
					throw new DOMException("cancelled", "NotAllowedError");
				}),
				create: vi.fn(),
			},
			configurable: true,
		});
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/passkeys/sign-in/options") {
				return answer(200, { challenge: "x" });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/login");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"Passkey sign-in was cancelled.",
		);
	});

	it("says plainly where the browser has no passkeys", async () => {
		noPasskeys();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/login");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("can't use passkeys"),
		);
	});
});

describe("accepting an invitation", () => {
	const invite = {
		workspace: "acme",
		role: "member",
		email: "bob@example.com",
		expires_at: "2027-01-01T00:00:00Z",
	};

	it("reads the token once, takes it out of the address bar, and shows the server's words for a bad one", async () => {
		window.history.replaceState({}, "", "/ui/invite#bad-token");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(404, {
					detail: "This invitation is not valid or has expired",
					hint: "Ask a hub admin for a new invitation.",
				});
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This invitation is not valid or has expired (Ask a hub admin for a new invitation.)",
		);
		expect(window.location.hash).toBe("");
		expect(calls.find((call) => call.path === "/auth/invite/lookup")?.body).toEqual({
			token: "bad-token",
		});
		expect(screen.queryByLabelText("Handle")).toBeNull();
	});

	it("shows no alert when an invitation lookup's confirmation is cancelled", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(403, { code: "confirmation_required", message: "Confirm it's you first" });
			}
			if (call.path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: true, passkeys: [], passkey: null });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(1));
		answerConfirmation(false);
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(0));
		await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
	});

	it("says a link has no token and asks nothing", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This invitation link has no token.",
		);
		expect(calls.some((call) => call.path === "/auth/invite/lookup")).toBe(false);
	});

	it("accepts a password invitation, showing the QR after the handle and recovery codes only after accepting", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			if (call.path === "/auth/invite/password/options") {
				return answer(200, { secret: "JBSWY3DPEHPK3PXP", expires_at: "2026-01-01T00:15:00Z" });
			}
			if (call.path === "/auth/invite/accept") {
				return answer(200, {
					user: "bob",
					workspace: "acme",
					role: "member",
					recovery_codes: ["AAAAA-BBBBB", "CCCCC-DDDDD"],
				});
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ user: { ...account().user, handle: "bob" } }));
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/invite");

		expect(await screen.findByText("Join acme")).toBeTruthy();
		expect(window.location.hash).toBe("");
		expect(screen.queryByText("AAAAA-BBBBB")).toBeNull();

		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bob" } });
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Bob" } });
		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));

		expect(await screen.findByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		expect(screen.getByRole("img", { name: "QR code for bob's authenticator app" })).toBeTruthy();
		expect((screen.getByLabelText("Handle") as HTMLInputElement).value).toBe("bob");
		expect(screen.queryByText("AAAAA-BBBBB")).toBeNull();
		expect(totpAddress("bob", "JBSWY3DPEHPK3PXP")).toBe(
			"otpauth://totp/udl:bob?secret=JBSWY3DPEHPK3PXP&issuer=udl",
		);

		fireEvent.change(screen.getByLabelText("Password"), {
			target: { value: "correct horse battery" },
		});
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Create account" }));

		expect(await screen.findByRole("heading", { name: "You're in" })).toBeTruthy();
		const recovery = screen.getByRole("list", { name: "Recovery codes" });
		expect(within(recovery).getByText("AAAAA-BBBBB")).toBeTruthy();
		expect(within(recovery).getByText("CCCCC-DDDDD")).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/invite/accept")?.body).toEqual({
			token: "good-token",
			handle: "bob",
			display_name: "Bob",
			password: "correct horse battery",
			code: "123456",
		});
		expect(localStorage.length).toBe(0);

		const writeText = vi.fn(async () => undefined);
		Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
		const createObjectURL = vi.fn(() => "blob:recovery");
		const revokeObjectURL = vi.fn();
		Object.defineProperty(URL, "createObjectURL", {
			value: createObjectURL,
			configurable: true,
		});
		Object.defineProperty(URL, "revokeObjectURL", {
			value: revokeObjectURL,
			configurable: true,
		});
		fireEvent.click(screen.getByRole("button", { name: "Copy" }));
		expect(writeText).toHaveBeenCalledWith("AAAAA-BBBBB\nCCCCC-DDDDD");
		expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Download" }));
		expect(createObjectURL).toHaveBeenCalled();
		expect(revokeObjectURL).toHaveBeenCalledWith("blob:recovery");

		fireEvent.click(screen.getByRole("button", { name: "I've saved my recovery codes" }));
		expect(await screen.findByRole("heading", { level: 1, name: "Account" })).toBeTruthy();
	});

	it("keeps the secret and password and lets the handle change when it is taken", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		let attempts = 0;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			if (call.path === "/auth/invite/password/options") {
				return answer(200, { secret: "JBSWY3DPEHPK3PXP", expires_at: "2026-01-01T00:15:00Z" });
			}
			if (call.path === "/auth/invite/accept") {
				attempts += 1;
				if (attempts === 1) {
					return answer(409, {
						detail: "That handle is already taken",
						hint: "Choose another handle.",
					});
				}
				return answer(200, {
					user: "bobby",
					workspace: "acme",
					role: "member",
					recovery_codes: ["AAAAA-BBBBB"],
				});
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ user: { ...account().user, handle: "bobby" } }));
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/invite");

		expect(await screen.findByText("Join acme")).toBeTruthy();
		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bob" } });
		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));
		await screen.findByText("JBSWY3DPEHPK3PXP");
		fireEvent.change(screen.getByLabelText("Password"), {
			target: { value: "correct horse battery" },
		});
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Create account" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"That handle is already taken (Choose another handle.)",
		);
		expect(screen.getByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		expect((screen.getByLabelText("Password") as HTMLInputElement).value).toBe(
			"correct horse battery",
		);
		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bobby" } });
		expect(screen.getByRole("img", { name: "QR code for bobby's authenticator app" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Create account" }));

		expect(await screen.findByRole("heading", { name: "You're in" })).toBeTruthy();
		const accepts = calls.filter((call) => call.path === "/auth/invite/accept");
		expect(accepts).toHaveLength(2);
		expect(accepts[1]?.body).toEqual({
			token: "good-token",
			handle: "bobby",
			display_name: "bobby",
			password: "correct horse battery",
			code: "123456",
		});
	});

	it("says when recovery codes could not be copied", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			if (call.path === "/auth/invite/password/options") {
				return answer(200, { secret: "JBSWY3DPEHPK3PXP", expires_at: "2026-01-01T00:15:00Z" });
			}
			if (call.path === "/auth/invite/accept") {
				return answer(200, {
					user: "bob",
					workspace: "acme",
					role: "member",
					recovery_codes: ["AAAAA-BBBBB"],
				});
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
		draw("/ui/invite");

		expect(await screen.findByText("Join acme")).toBeTruthy();
		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bob" } });
		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));
		await screen.findByText("JBSWY3DPEHPK3PXP");
		fireEvent.change(screen.getByLabelText("Password"), {
			target: { value: "correct horse battery" },
		});
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Create account" }));
		await screen.findByRole("heading", { name: "You're in" });
		fireEvent.click(screen.getByRole("button", { name: "Copy" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("Could not copy"),
		);
	});

	it("starts over when the password step's secret expires", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			if (call.path === "/auth/invite/password/options") {
				return answer(200, { secret: "JBSWY3DPEHPK3PXP", expires_at: "2026-01-01T00:15:00Z" });
			}
			if (call.path === "/auth/invite/accept") {
				return answer(404, {
					detail: "This invitation is not valid or has expired",
					hint: "Ask a hub admin for a new invitation.",
				});
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");
		await screen.findByText("Join acme");
		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bob" } });
		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));
		await screen.findByText("JBSWY3DPEHPK3PXP");
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "longenough" } });
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Create account" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This invitation is not valid or has expired (Ask a hub admin for a new invitation.)",
		);
		fireEvent.click(screen.getByRole("button", { name: "Start over" }));
		expect(screen.getByRole("button", { name: "Use a passkey (recommended)" })).toBeTruthy();
	});

	it("accepts a passkey invitation", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		const keys = fakePasskeys();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			if (call.path === "/auth/invite/passkey/options") {
				return answer(200, { user: "bob", options: { challenge: "x" } });
			}
			if (call.path === "/auth/invite/passkey/verify") {
				return answer(200, { user: "bob", workspace: "acme" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ user: { ...account().user, handle: "bob" } }));
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/invite");
		await screen.findByText("Join acme");
		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bob" } });
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "Bob" } });
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));

		expect(await screen.findByRole("heading", { level: 1, name: "Account" })).toBeTruthy();
		expect(keys.create).toHaveBeenCalled();
		expect(calls.find((call) => call.path === "/auth/invite/passkey/verify")?.body).toEqual({
			token: "good-token",
			credential: { id: "cred-1", type: "public-key" },
			name: "Passkey",
		});
	});

	it("offers both ways again when a passkey prompt is cancelled", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		fakePasskeys();
		Object.defineProperty(navigator, "credentials", {
			value: {
				create: vi.fn(async () => {
					throw new DOMException("cancelled", "NotAllowedError");
				}),
				get: vi.fn(),
			},
			configurable: true,
		});
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			if (call.path === "/auth/invite/passkey/options") {
				return answer(200, { user: "bob", options: { challenge: "x" } });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");
		await screen.findByText("Join acme");
		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bob" } });
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("Passkey setup was cancelled"),
		);
		expect(screen.getByRole("button", { name: "Use a passkey (recommended)" })).toBeTruthy();
		expect(
			screen.getByRole("button", { name: "Use a password and authenticator app" }),
		).toBeTruthy();
	});

	it("says plainly where the browser has no passkeys on an invitation", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		noPasskeys();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");
		await screen.findByText("Join acme");
		fireEvent.change(screen.getByLabelText("Handle"), { target: { value: "bob" } });
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("can't use passkeys"),
		);
	});

	it("drops the invitation token when the page is left, so a later visit with no fragment has none", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");
		expect(await screen.findByText("Join acme")).toBeTruthy();
		cleanup();
		window.history.replaceState({}, "", "/ui/invite");
		draw("/ui/invite");
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This invitation link has no token.",
		);
	});

	it("asks for a handle before starting either way", async () => {
		window.history.replaceState({}, "", "/ui/invite#good-token");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/invite/lookup") {
				return answer(200, invite);
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/invite");
		await screen.findByText("Join acme");
		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Enter a handle first.");
	});
});

describe("using a sign-in reset link", () => {
	const reset = {
		user: "alice",
		display_name: "Alice",
		expires_at: "2026-12-25T00:00:00Z",
	};

	it("reads the token once, takes it out of the address bar, and shows the server's words for a bad one", async () => {
		window.history.replaceState({}, "", "/ui/reset#bad-token");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(404, {
					detail: "This sign-in reset link is not valid or has expired",
					hint: "Ask a hub admin for a new link.",
				});
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/reset");

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This sign-in reset link is not valid or has expired (Ask a hub admin for a new link.)",
		);
		expect(window.location.hash).toBe("");
		expect(calls.find((call) => call.path === "/auth/reset/lookup")?.body).toEqual({
			token: "bad-token",
		});
		expect(screen.queryByLabelText("Password")).toBeNull();
	});

	it("says a link has no token and asks nothing", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/reset");

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This reset link has no token.",
		);
		expect(calls.some((call) => call.path === "/auth/reset/lookup")).toBe(false);
	});

	it("says what a reset ends before the choice", async () => {
		window.history.replaceState({}, "", "/ui/reset#good-token");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(200, reset);
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/reset");

		const warning = await screen.findByText(
			"Your old passkeys, password, authenticator app and recovery codes stop working, you are signed out everywhere, and programs you connected must be connected again.",
		);
		const button = screen.getByRole("button", { name: "Use a passkey (recommended)" });
		expect(warning.compareDocumentPosition(button) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
	});

	it("resets with a new password and authenticator app, showing recovery codes only after accepting", async () => {
		window.history.replaceState({}, "", "/ui/reset#good-token");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(200, reset);
			}
			if (call.path === "/auth/reset/password/options") {
				return answer(200, { secret: "JBSWY3DPEHPK3PXP", expires_at: "2026-12-24T00:10:00Z" });
			}
			if (call.path === "/auth/reset/password/accept") {
				return answer(200, {
					user: "alice",
					recovery_codes: ["AAAAA-BBBBB", "CCCCC-DDDDD"],
				});
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/reset");

		expect(await screen.findByText("Reset your sign-in")).toBeTruthy();
		expect(screen.getByText(/Choose a new way in for alice \(Alice\)/)).toBeTruthy();
		expect(window.location.hash).toBe("");
		expect(screen.queryByText("AAAAA-BBBBB")).toBeNull();

		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));
		expect(await screen.findByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		expect(screen.getByRole("img", { name: "QR code for alice's authenticator app" })).toBeTruthy();
		expect(screen.queryByText("AAAAA-BBBBB")).toBeNull();

		fireEvent.change(screen.getByLabelText("Password"), {
			target: { value: "correct horse battery" },
		});
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Set a new password" }));

		expect(await screen.findByRole("heading", { name: "You're in" })).toBeTruthy();
		const recovery = screen.getByRole("list", { name: "Recovery codes" });
		expect(within(recovery).getByText("AAAAA-BBBBB")).toBeTruthy();
		expect(within(recovery).getByText("CCCCC-DDDDD")).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/reset/password/accept")?.body).toEqual({
			token: "good-token",
			password: "correct horse battery",
			code: "123456",
		});
		expect(localStorage.length).toBe(0);

		fireEvent.click(screen.getByRole("button", { name: "I've saved my recovery codes" }));
		expect(await screen.findByRole("heading", { level: 1, name: "Account" })).toBeTruthy();
	});

	it("keeps the secret and password after a failure and starts over when asked", async () => {
		window.history.replaceState({}, "", "/ui/reset#good-token");
		let options = 0;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(200, reset);
			}
			if (call.path === "/auth/reset/password/options") {
				options += 1;
				return options === 1
					? answer(500, { message: "The secret store is away" })
					: answer(200, { secret: "JBSWY3DPEHPK3PXP", expires_at: "2026-12-24T00:10:00Z" });
			}
			if (call.path === "/auth/reset/password/accept") {
				return answer(404, {
					detail: "This reset's password setup has expired",
					hint: "Start again from the reset link.",
				});
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/reset");
		await screen.findByText("Reset your sign-in");
		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"The secret store is away",
		);
		fireEvent.click(screen.getByRole("button", { name: "Use a password and authenticator app" }));
		await screen.findByText("JBSWY3DPEHPK3PXP");
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "longenough" } });
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Set a new password" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This reset's password setup has expired (Start again from the reset link.)",
		);
		expect(screen.getByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		expect((screen.getByLabelText("Password") as HTMLInputElement).value).toBe("longenough");
		fireEvent.click(screen.getByRole("button", { name: "Start over" }));
		expect(screen.getByRole("button", { name: "Use a passkey (recommended)" })).toBeTruthy();
	});

	it("accepts a passkey reset", async () => {
		window.history.replaceState({}, "", "/ui/reset#good-token");
		const keys = fakePasskeys();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(200, { ...reset, display_name: "alice" });
			}
			if (call.path === "/auth/reset/passkey/options") {
				return answer(200, { user: "alice", options: { challenge: "x" } });
			}
			if (call.path === "/auth/reset/passkey/verify") {
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/reset");
		await screen.findByText("Reset your sign-in");
		expect(screen.getByText(/Choose a new way in for alice\./)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));

		expect(await screen.findByRole("heading", { level: 1, name: "Account" })).toBeTruthy();
		expect(keys.create).toHaveBeenCalled();
		expect(calls.find((call) => call.path === "/auth/reset/passkey/verify")?.body).toEqual({
			token: "good-token",
			credential: { id: "cred-1", type: "public-key" },
			name: "Passkey",
		});
	});

	it("offers both ways again when a passkey prompt is cancelled or the server fails", async () => {
		window.history.replaceState({}, "", "/ui/reset#good-token");
		fakePasskeys();
		let options = 0;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(200, reset);
			}
			if (call.path === "/auth/reset/passkey/options") {
				options += 1;
				return options === 1
					? answer(500, { message: "No passkeys now" })
					: answer(200, { user: "alice", options: { challenge: "x" } });
			}
			if (call.path === "/auth/reset/passkey/verify") {
				return answer(500, { message: "The passkey was refused" });
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/reset");
		await screen.findByText("Reset your sign-in");
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "No passkeys now");
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"The passkey was refused",
		);
		expect(screen.getByRole("button", { name: "Use a passkey (recommended)" })).toBeTruthy();

		Object.defineProperty(navigator, "credentials", {
			value: {
				create: vi.fn(async () => {
					throw new DOMException("cancelled", "NotAllowedError");
				}),
				get: vi.fn(),
			},
			configurable: true,
		});
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("Passkey setup was cancelled"),
		);
	});

	it("says plainly where the browser has no passkeys on a reset link", async () => {
		window.history.replaceState({}, "", "/ui/reset#good-token");
		noPasskeys();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(200, reset);
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/reset");
		await screen.findByText("Reset your sign-in");
		fireEvent.click(screen.getByRole("button", { name: "Use a passkey (recommended)" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("can't use passkeys"),
		);
	});

	it("drops the reset token when the page is left, so a later visit with no fragment has none", async () => {
		window.history.replaceState({}, "", "/ui/reset#good-token");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/reset/lookup") {
				return answer(200, reset);
			}
			return answer(401, { message: "no" });
		});
		draw("/ui/reset");
		expect(await screen.findByText("Reset your sign-in")).toBeTruthy();
		cleanup();
		window.history.replaceState({}, "", "/ui/reset");
		draw("/ui/reset");
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This reset link has no token.",
		);
	});
});

describe("the account page", () => {
	function hubAccount(overrides: Partial<Account> = {}) {
		return serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account(overrides));
			}
			if (call.path === "/sites") {
				return answer(200, EMPTY);
			}
			return answer(200, EMPTY);
		});
	}

	it("chooses a start page on the account page, including settings pages", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ reads: ["downloads", "events", "settings"] }));
			}
			if (call.path === "/session/preferences" && call.method === "GET") {
				return answer(200, { start_page: { to: "/events" } });
			}
			if (call.path === "/session/preferences/start_page" && call.method === "PUT") {
				return new Response(null, { status: 204 });
			}
			if (call.path === "/sites") {
				return answer(200, EMPTY);
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		usePeople.setState({
			available: true,
			viewer: "person",
			hubAdmin: false,
			reads: ["downloads", "events", "settings"],
		});
		draw("/ui/account");
		const select = (await screen.findByLabelText("Start page")) as HTMLSelectElement;
		expect(select.value).toBe("/events");
		expect(within(select).getByRole("option", { name: "General" })).toBeTruthy();
		expect(within(select).getByRole("option", { name: "Account" })).toBeTruthy();
		fireEvent.change(select, { target: { value: "/chains" } });
		await waitFor(() =>
			expect(
				calls.find(
					(call) => call.path === "/session/preferences/start_page" && call.method === "PUT",
				)?.body,
			).toEqual({ value: { to: "/chains" } }),
		);
	});

	it("chooses a typing mode on the account page", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({}));
			}
			if (call.path === "/session/preferences" && call.method === "GET") {
				return answer(200, { typing: { mode: "vim" } });
			}
			if (call.path === "/session/preferences/typing" && call.method === "PUT") {
				return new Response(null, { status: 204 });
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByRole("heading", { name: "Typing" })).toBeTruthy();
		const select = screen.getByLabelText<HTMLSelectElement>("Typing mode");
		expect(select.value).toBe("vim");
		fireEvent.change(select, { target: { value: "emacs" } });
		await waitFor(() =>
			expect(
				calls.find((call) => call.path === "/session/preferences/typing" && call.method === "PUT")
					?.body,
			).toEqual({ value: { mode: "emacs" } }),
		);
	});

	it("says plainly that the API key has no account page", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			return answer(401, { message: "no" });
		});
		session.setState({ state: "signed-in" });
		usePeople.setState({ available: true, viewer: "key", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByText(/signed in with this hub's API key/)).toBeTruthy();
	});

	it("says plainly that a standalone udl has no account page", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(404, { message: "no" });
			}
			return answer(401, { message: "no" });
		});
		session.setState({ state: "signed-in" });
		usePeople.setState({ available: false, viewer: "key", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByText(/isn't a hub/)).toBeTruthy();
	});

	it("shows a retry instead of an endless spinner when the account fails to load", async () => {
		let fail = true;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return fail ? answer(500, { message: "The database is away" }) : answer(200, account());
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "The database is away");
		fail = false;
		fireEvent.click(screen.getByRole("button", { name: "Try again" }));
		expect(await screen.findByText("Alice")).toBeTruthy();
	});

	it("keeps the layout and offers Try again when /auth/account fails on first navigation", async () => {
		let calls = 0;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				calls += 1;
				return calls === 1
					? answer(500, { message: "The database is away" })
					: answer(200, account());
			}
			if (call.path === "/sites") {
				return answer(200, EMPTY);
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		draw("/ui/account");
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "The database is away");
		expect(screen.queryByText(/isn't paired/)).toBeNull();
		expect(screen.queryByRole("link", { name: "Account" })).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Try again" }));
		expect(await screen.findByText("Alice")).toBeTruthy();
		expect(screen.getAllByRole("link", { name: "Account" }).length).toBeGreaterThan(0);
	});

	it("a member sees the pages whose area is in reads, and Settings for Account", async () => {
		hubAccount({ reads: ["downloads", "events"] });
		draw("/ui/downloads");
		expect(await screen.findByRole("heading", { name: "Downloads" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "Downloads" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "Events" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
		expect(screen.queryByRole("link", { name: "Account" })).toBeNull();
		expect(screen.queryByRole("link", { name: "AI" })).toBeNull();
		expect(screen.getByRole("button", { name: "Sign out" })).toBeTruthy();
	});

	it("a page their role doesn't include shows one plain sentence, not an error or an empty page", async () => {
		hubAccount({ reads: ["downloads"] });
		draw("/ui/settings");
		expect(await screen.findByText("Your role doesn't include this page.")).toBeTruthy();
		expect(screen.queryByRole("heading", { name: "Settings" })).toBeNull();
		expect(screen.queryByRole("alert")).toBeNull();
		expect(screen.getAllByRole("link", { name: "Account" }).length).toBeGreaterThan(0);
	});

	it("a plugin's page is read by its namespace", async () => {
		hubAccount({ reads: [] });
		draw("/ui/p/orch/");
		expect(await screen.findByText("Your role doesn't include this page.")).toBeTruthy();
	});

	it("a UI-only plugin's page is open to everybody and stays in the navigation", async () => {
		const uiOnly: UIPluginInfo = {
			name: "pages",
			version: "0.1.0",
			base_url: "/ui/plugins/pages/",
			entry_url: "/ui/plugins/pages/index.js",
			styles: [],
			isolation: "shadow",
			contributes: { nav: [{ title: "Pages", route: "home" }] },
			plugin: null,
		};
		setPlugins([uiOnly], []);
		registerPlugins([uiOnly]);
		hubAccount({ reads: [] });
		draw("/ui/p/pages/");
		expect(await screen.findByRole("link", { name: "Pages" })).toBeTruthy();
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("shows the usual not-found page for an address that does not exist", async () => {
		hubAccount({ reads: ["downloads"] });
		draw("/ui/nowhere");
		expect(await screen.findByText("Not Found")).toBeTruthy();
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("opens no events stream without events.read, and reloads lists when the page comes back", async () => {
		let streams = 0;
		class Counting extends QuietEventSource {
			constructor(url: string | URL) {
				super(url);
				streams += 1;
			}
		}
		vi.stubGlobal("EventSource", Counting);
		const calls = hubAccount({ reads: ["downloads"] });
		let visible: DocumentVisibilityState = "hidden";
		Object.defineProperty(document, "visibilityState", {
			configurable: true,
			get: () => visible,
		});
		try {
			draw("/ui/");
			expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeTruthy();
			expect(streams).toBe(0);
			expect(screen.queryByText("connecting")).toBeNull();
			const before = calls.filter((call) => call.path === "/sites").length;
			visible = "visible";
			document.dispatchEvent(new Event("visibilitychange"));
			await waitFor(() =>
				expect(calls.filter((call) => call.path === "/sites").length).toBeGreaterThan(before),
			);
		} finally {
			Reflect.deleteProperty(document, "visibilityState");
		}
	});

	it("opens the events stream when the person has events.read", async () => {
		let streams = 0;
		class Counting extends QuietEventSource {
			constructor(url: string | URL) {
				super(url);
				streams += 1;
			}
		}
		vi.stubGlobal("EventSource", Counting);
		hubAccount({ reads: ["downloads", "events"] });
		draw("/ui/");
		expect(await screen.findByRole("heading", { name: "Dashboard" })).toBeTruthy();
		expect(streams).toBe(1);
	});

	it("shows a hub admin the ordinary nav and Settings", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ user: { ...account().user, hub_admin: true } }));
			}
			return answer(200, EMPTY);
		});
		draw("/ui/downloads");
		expect(await screen.findByRole("heading", { name: "Downloads" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "Downloads" })).toBeTruthy();
	});

	it("protects the only way in and removes another passkey after asking", async () => {
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Laptop",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		let current = account({ passkeys: [passkey], has_password: false });
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.method === "DELETE" && call.path === "/auth/account/passkeys/cred-1") {
				current = account({ passkeys: [], has_password: false });
				return new Response(null, { status: 204 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		const remove = await screen.findByRole("button", { name: "Remove passkey Laptop" });
		expect((remove as HTMLButtonElement).disabled).toBe(true);
		expect(screen.getByText(/only way in/)).toBeTruthy();
		expect(screen.getByText(/Add another passkey or a password first/)).toBeTruthy();
		expect(screen.getByRole("button", { name: "Add a password" })).toBeTruthy();
		expect(screen.queryByText("Second factor")).toBeNull();
		expect(calls.some((call) => call.method === "DELETE")).toBe(false);
	});

	it("removes a passkey after asking when another way in exists", async () => {
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Laptop",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		let current = account({ passkeys: [passkey], has_password: true });
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.method === "DELETE" && call.path === "/auth/account/passkeys/cred-1") {
				current = account({ passkeys: [], has_password: true });
				return new Response(null, { status: 204 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Remove passkey Laptop" }));
		const dialog = await screen.findByRole("dialog");
		expect(dialog.textContent).toContain('Remove the passkey "Laptop"');
		fireEvent.click(within(dialog).getByRole("button", { name: "Remove passkey" }));
		await waitFor(() => {
			expect(calls.some((call) => call.method === "DELETE")).toBe(true);
		});
	});

	it("names each passkey's rename and remove buttons for a screen reader", async () => {
		const passkeys = [
			{
				id: "p1",
				credential_id: "cred-1",
				name: "Laptop",
				transports: ["internal"],
				rp_id: "localhost",
				sign_count: 1,
				created_at: "2026-01-01T00:00:00Z",
				last_used_at: null,
			},
			{
				id: "p2",
				credential_id: "cred-2",
				name: "Phone",
				transports: ["internal"],
				rp_id: "localhost",
				sign_count: 1,
				created_at: "2026-01-02T00:00:00Z",
				last_used_at: null,
			},
		];
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ passkeys, has_password: true }));
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByRole("button", { name: "Rename Laptop" })).toBeTruthy();
		expect(screen.getByRole("button", { name: "Rename Phone" })).toBeTruthy();
		expect(screen.getByRole("button", { name: "Remove passkey Laptop" })).toBeTruthy();
		expect(screen.getByRole("button", { name: "Remove passkey Phone" })).toBeTruthy();
	});

	it("renames a passkey in place, keeps the name, and cancels on Escape", async () => {
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Passkey",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		let current = account({ passkeys: [passkey], has_password: true });
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.method === "PATCH" && call.path === "/auth/account/passkeys/cred-1") {
				const body = call.body as { name?: string };
				current = account({
					passkeys: [{ ...passkey, name: body.name ?? passkey.name }],
					has_password: true,
				});
				return answer(200, { renamed: true });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		const rename = await screen.findByRole("button", { name: "Rename Passkey" });
		expect(screen.getByText(/kept in udl only/)).toBeTruthy();
		fireEvent.click(rename);
		const field = screen.getByLabelText("New name for Passkey");
		fireEvent.change(field, { target: { value: "1Password" } });
		fireEvent.keyDown(field, { key: "Enter" });
		await waitFor(() => {
			expect(calls.some((call) => call.method === "PATCH")).toBe(true);
		});
		expect(calls.find((call) => call.method === "PATCH")?.body).toEqual({ name: "1Password" });
		expect(await screen.findByText("Passkey renamed.")).toBeTruthy();
		expect(await screen.findByText("1Password")).toBeTruthy();
		await waitFor(() => {
			expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rename 1Password" }));
		});
		fireEvent.click(screen.getByRole("button", { name: "Rename 1Password" }));
		const again = screen.getByLabelText("New name for 1Password");
		fireEvent.change(again, { target: { value: "Nope" } });
		fireEvent.keyDown(again, { key: "Escape" });
		expect(screen.queryByLabelText("New name for 1Password")).toBeNull();
		expect(screen.getByText("1Password")).toBeTruthy();
		await waitFor(() => {
			expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rename 1Password" }));
		});
	});

	it("says why a rename was refused and keeps the field", async () => {
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Passkey",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ passkeys: [passkey], has_password: true }));
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.method === "PATCH") {
				return answer(400, { message: "A passkey's name must be 1 to 100 characters" });
			}
			if (call.path === "/hub/notices") {
				return answer(200, { notices: [], unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Rename Passkey" }));
		const field = screen.getByLabelText("New name for Passkey");
		fireEvent.change(field, { target: { value: "Too long" } });
		const save = screen.getByRole("button", { name: "Save" });
		save.focus();
		expect(document.activeElement).toBe(save);
		fireEvent.click(save);
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"A passkey's name must be 1 to 100 characters",
		);
		expect((screen.getByLabelText("New name for Passkey") as HTMLInputElement).value).toBe(
			"Too long",
		);
		await waitFor(() => {
			expect(document.activeElement).toBe(screen.getByLabelText("New name for Passkey"));
		});
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		await waitFor(() => {
			expect(document.activeElement).toBe(screen.getByRole("button", { name: "Rename Passkey" }));
		});
	});

	it("caps passkey names at 100 characters and refuses an empty rename", async () => {
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Passkey",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ passkeys: [passkey], has_password: true }));
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices") {
				return answer(200, { notices: [], unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		const addField = await screen.findByLabelText("Passkey name");
		expect((addField as HTMLInputElement).maxLength).toBe(100);
		fireEvent.click(await screen.findByRole("button", { name: "Rename Passkey" }));
		const field = screen.getByLabelText("New name for Passkey") as HTMLInputElement;
		expect(field.maxLength).toBe(100);
		fireEvent.change(field, { target: { value: "   " } });
		fireEvent.click(screen.getByRole("button", { name: "Save" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"Enter a name for the passkey.",
		);
		expect(calls.some((call) => call.method === "PATCH")).toBe(false);
		expect(screen.getByLabelText("New name for Passkey")).toBeTruthy();
	});

	it("says in the passkey question that removing the one signed in with signs you out", async () => {
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Laptop",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		let current = account({
			passkeys: [passkey],
			has_password: true,
			signed_in_with: "passkey:cred-1",
		});
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.method === "DELETE" && call.path === "/auth/account/passkeys/cred-1") {
				current = account({ passkeys: [], has_password: true, signed_in_with: "passkey:cred-1" });
				return answer(200, { signed_out: true });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Remove passkey Laptop" }));
		const dialog = await screen.findByRole("dialog");
		expect(dialog.textContent).toContain("signs you out of this browser");
		fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
	});

	it("cancelling the confirmation leaves the account page as it was and shows no error", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/password") {
				return answer(403, { code: "confirmation_required", message: "Confirm it's you" });
			}
			if (call.path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: true, passkeys: [], passkey: null });
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices") {
				return answer(200, { notices: [], unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		const passwordCard = (await screen.findByRole("heading", { name: "Password" })).closest(
			"section",
		) as HTMLElement;
		fireEvent.change(within(passwordCard).getByLabelText("New password"), {
			target: { value: "a new password" },
		});
		fireEvent.click(within(passwordCard).getByRole("button", { name: "Change password" }));
		const dialog = await screen.findByRole("dialog");
		expect(dialog.textContent).toContain("Confirm it's you");
		fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
		await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
		expect(screen.queryByText(/Confirm it's you before/)).toBeNull();
		expect(screen.queryByRole("alert")).toBeNull();
		expect((within(passwordCard).getByLabelText("New password") as HTMLInputElement).value).toBe(
			"a new password",
		);
	});

	it("lists changes by others on the account page and marks them seen by keyboard", async () => {
		const notice = {
			id: "n1",
			what: "member_added",
			workspace: "a",
			by: "owner",
			at: "2026-01-02T03:04:05Z",
			seen: false,
		};
		let current = [notice];
		let noticeReads = 0;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ memberships: [{ workspace: "a", role: "member" }] }));
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices" && call.method === "GET") {
				noticeReads += 1;
				return answer(200, {
					notices: current,
					unseen: current.filter((one) => !one.seen).length,
				});
			}
			if (call.path === "/hub/notices/seen" && call.method === "POST") {
				current = current.map((one) => ({ ...one, seen: true, workspace: "from the server" }));
				return answer(200, { marked: 1, unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({
			available: true,
			viewer: "person",
			hubAdmin: false,
		});
		draw("/ui/account");

		const list = await screen.findByRole("list", { name: "News about your access" });
		expect(within(list).getByRole("listitem")).toBeTruthy();
		expect(within(list).getByText("You were added to a workspace: a")).toBeTruthy();
		expect(
			within(list).getByLabelText(/You were added to a workspace: a, by owner, .*, unread/),
		).toBeTruthy();
		const mark = screen.getByRole("button", { name: "Mark as read" });
		mark.focus();
		expect(document.activeElement).toBe(mark);
		const readsBefore = noticeReads;
		fireEvent.keyDown(mark, { key: "Enter" });
		mark.click();
		expect(await screen.findByText("1 entry marked as read.")).toBeTruthy();
		expect(calls.find((call) => call.path === "/hub/notices/seen")?.method).toBe("POST");
		expect(calls.find((call) => call.path === "/hub/notices/seen")?.body).toEqual({
			until: "2026-01-02T03:04:05Z",
		});
		expect(await screen.findByText("You were added to a workspace: from the server")).toBeTruthy();
		expect(noticeReads).toBe(readsBefore + 1);
		expect(usePeople.getState().notices?.every((one) => one.seen)).toBe(true);
		expect(screen.queryByRole("button", { name: "Mark as read" })).toBeNull();
	});

	it("shows a notice for another device signed in to the account, with its browser", async () => {
		let current = [
			{
				id: "n-device",
				what: "signed_in_elsewhere",
				workspace: null,
				by: "Firefox on Linux",
				at: "2026-01-02T03:04:05Z",
				seen: false,
			},
		];
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices" && call.method === "GET") {
				return answer(200, {
					notices: current,
					unseen: current.filter((one) => !one.seen).length,
				});
			}
			if (call.path === "/hub/notices/seen" && call.method === "POST") {
				current = current.map((one) => ({ ...one, seen: true }));
				return answer(200, { marked: 1, unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		const list = await screen.findByRole("list", { name: "News about your access" });
		expect(within(list).getByText("Another device was signed in to your account")).toBeTruthy();
		expect(within(list).getByText(/With Firefox on Linux/)).toBeTruthy();
		expect(within(list).getByLabelText(/, with Firefox on Linux, .*, unread$/)).toBeTruthy();
		expect(
			within(list).getByRole("link", { name: "Not you? End that session" }).getAttribute("href"),
		).toBe("/ui/account#sessions");
		fireEvent.click(screen.getByRole("button", { name: "Mark as read" }));
		expect(await screen.findByText("1 entry marked as read.")).toBeTruthy();
		expect(usePeople.getState().notices?.every((one) => one.seen)).toBe(true);
	});

	it("shows a notice that a password was added to the account and clears it", async () => {
		let current = [
			{
				id: "n-password",
				what: "password_added",
				workspace: null,
				by: "alice",
				at: "2026-01-02T03:04:05Z",
				seen: false,
			},
		];
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices" && call.method === "GET") {
				return answer(200, {
					notices: current,
					unseen: current.filter((one) => !one.seen).length,
				});
			}
			if (call.path === "/hub/notices/seen" && call.method === "POST") {
				current = current.map((one) => ({ ...one, seen: true }));
				return answer(200, { marked: 1, unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		const list = await screen.findByRole("list", { name: "News about your access" });
		expect(within(list).getByText("A password was added to your account")).toBeTruthy();
		expect(
			within(list)
				.getByRole("link", { name: "Not you? Look at your password" })
				.getAttribute("href"),
		).toBe("/ui/account#password");
		fireEvent.click(screen.getByRole("button", { name: "Mark as read" }));
		expect(await screen.findByText("1 entry marked as read.")).toBeTruthy();
		expect(usePeople.getState().notices?.every((one) => one.seen)).toBe(true);
	});

	it("says what the card is about, and why the news couldn't be read (45.46)", async () => {
		let works = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices") {
				return works
					? answer(200, { notices: [], unseen: 0 })
					: answer(503, { detail: "The hub is starting." });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");

		const heading = await screen.findByRole("heading", { name: "News about your access" });
		const card = heading.closest("section");
		if (card === null) {
			throw new Error("the heading stands in no card");
		}
		expect(card.textContent).toContain("Nothing to do if you recognise these.");
		expect((await within(card).findByRole("alert")).textContent).toBe("The hub is starting.");
		works = true;
		fireEvent.click(within(card).getByRole("button", { name: "Try again" }));
		expect(await within(card).findByText("No news yet.")).toBeTruthy();
		expect(within(card).queryByRole("alert")).toBeNull();
	});

	describe("an address that names one of the account page's cards (45.46)", () => {
		const moved: string[] = [];
		let calls: Call[] = [];

		beforeEach(() => {
			moved.length = 0;
			Element.prototype.scrollIntoView = function (this: Element) {
				moved.push(this.id);
			};
			calls = serve((call) => {
				if (call.path === "/auth/methods") {
					return answer(200, { people: true, oauth: true });
				}
				if (call.path === "/auth/account") {
					return answer(200, account());
				}
				if (call.path === "/auth/account/oauth/grants") {
					return answer(200, { grants: [] });
				}
				if (call.path === "/hub/notices") {
					return answer(200, { notices: [], unseen: 0 });
				}
				return answer(200, EMPTY);
			});
			usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		});

		afterEach(() => {
			Reflect.deleteProperty(Element.prototype, "scrollIntoView");
		});

		it.each([
			["access-news", "News about your access"],
			["password", "Password"],
			["sessions", "Sessions"],
		])("goes to #%s once the account is there, with the keyboard too", async (id, title) => {
			draw(`/ui/account#${id}`);

			const heading = await screen.findByRole("heading", { name: title });

			await waitFor(() => expect(document.activeElement).toBe(heading));
			expect(moved).toContain(id);
		});

		it("goes there again when the same address is followed a second time", async () => {
			const router = draw("/ui/account#sessions");
			const heading = await screen.findByRole("heading", { name: "Sessions" });
			await waitFor(() => expect(document.activeElement).toBe(heading));
			heading.blur();
			expect(document.activeElement).not.toBe(heading);

			act(() => router.history.push("/ui/account#sessions"));

			await waitFor(() => expect(document.activeElement).toBe(heading));
		});

		it("stays at the top for an address without a card, or with one it doesn't know", async () => {
			draw("/ui/account#nothing");
			await screen.findByRole("heading", { name: "Sessions" });
			expect(moved).toEqual([]);
			expect(document.activeElement).toBe(document.body);
		});

		it("leaves the page where it is when the account is read again", async () => {
			draw("/ui/account#sessions");
			const heading = await screen.findByRole("heading", { name: "Sessions" });
			await waitFor(() => expect(document.activeElement).toBe(heading));
			heading.blur();
			const before = moved.length;
			const reads = () => calls.filter((call) => call.path === "/auth/account").length;
			const readsBefore = reads();

			act(() => publishChangeReload());
			await waitFor(() => expect(reads()).toBe(readsBefore + 1));
			await act(async () => {});

			expect(moved).toHaveLength(before);
			expect(document.activeElement).not.toBe(heading);
		});
	});

	it("still shows the news after being removed from the last workspace", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ memberships: [] }));
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices") {
				return answer(200, {
					notices: [
						{
							id: "n2",
							what: "member_removed",
							workspace: "a",
							by: "owner",
							at: "2026-01-02T03:04:05Z",
							seen: false,
						},
					],
					unseen: 1,
				});
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");

		expect(await screen.findByText("You were removed from a workspace: a")).toBeTruthy();
		expect(screen.getByText("No workspaces yet.")).toBeTruthy();
	});

	it("adds a passkey, and says when adding one was cancelled", async () => {
		fakePasskeys();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/passkeys/register/options") {
				return answer(200, { challenge: "x" });
			}
			if (call.path === "/auth/passkeys/register/verify") {
				return answer(200, {});
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.change(await screen.findByLabelText("Passkey name"), {
			target: { value: "Phone" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add a passkey" }));
		expect(await screen.findByText("Passkey added.")).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/passkeys/register/verify")?.body).toEqual({
			user: "alice",
			credential: { id: "cred-1", type: "public-key" },
			name: "Phone",
		});

		Object.defineProperty(navigator, "credentials", {
			value: {
				create: vi.fn(async () => {
					throw new DOMException("cancelled", "NotAllowedError");
				}),
				get: vi.fn(),
			},
			configurable: true,
		});
		fireEvent.click(screen.getByRole("button", { name: "Add a passkey" }));
		expect(await screen.findByText("Adding a passkey was cancelled.")).toBeTruthy();
	});

	it("changes the password and reports how many other sessions ended", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/password") {
				return answer(200, { ended_sessions: 2 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.change(await screen.findByLabelText("New password"), {
			target: { value: "new password" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Change password" }));
		expect(await screen.findByText("Password changed. 2 other sessions ended.")).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/account/password")?.body).toEqual({
			new_password: "new password",
		});
	});

	it("sets up a new second factor and shows recovery codes only after confirming it", async () => {
		let current = account({
			totp: { configured: false, confirmed: false },
			recovery_codes_left: 0,
		});
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.path === "/auth/account/totp/setup") {
				return answer(200, {
					secret: "JBSWY3DPEHPK3PXP",
					recovery_codes: ["NEW-CODE-1", "NEW-CODE-2"],
				});
			}
			if (call.path === "/auth/account/totp/confirm") {
				current = account({
					totp: { configured: true, confirmed: true },
					recovery_codes_left: 2,
				});
				return answer(200, {});
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Set up second factor" }));
		expect(await screen.findByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		expect(screen.queryByText("NEW-CODE-1")).toBeNull();
		fireEvent.change(screen.getByLabelText("Code from the new authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Confirm new second factor" }));
		expect(await screen.findByText("NEW-CODE-1")).toBeTruthy();
		expect(screen.getByText("NEW-CODE-2")).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/account/totp/setup")?.body).toEqual({});
		expect(calls.find((call) => call.path === "/auth/account/totp/confirm")?.body).toEqual({
			code: "123456",
		});
	});

	it("adds a password to a passkey-only account after confirming it's you, showing recovery codes only after the code is right", async () => {
		fakePasskeys();
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Laptop",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		let current = account({
			passkeys: [passkey],
			has_password: false,
			totp: { configured: false, confirmed: false },
			recovery_codes_left: 0,
		});
		let confirmed = false;
		let attempts = 0;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.path === "/auth/account/password/setup") {
				if (!confirmed) {
					return answer(403, {
						code: "confirmation_required",
						message: "Confirm it's you before changing how you sign in",
					});
				}
				return answer(200, { secret: "JBSWY3DPEHPK3PXP" });
			}
			if (call.path === "/auth/account/confirm/options") {
				return answer(200, {
					password: false,
					totp: false,
					passkeys: [passkey],
					passkey: { challenge: "c" },
				});
			}
			if (call.path === "/auth/account/confirm") {
				confirmed = true;
				return answer(200, { confirmed: true });
			}
			if (call.path === "/auth/account/password/confirm") {
				attempts += 1;
				if (attempts === 1) {
					return answer(401, { message: "That second-factor code is not valid" });
				}
				current = account({
					passkeys: [passkey],
					has_password: true,
					totp: { configured: true, confirmed: true },
					recovery_codes_left: 2,
				});
				return answer(200, { added: true, recovery_codes: ["CODE-1", "CODE-2"] });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Add a password" }));
		const dialog = await screen.findByRole("dialog");
		expect(dialog.textContent).toContain("Confirm it's you");
		fireEvent.click(within(dialog).getByRole("button", { name: "Use a passkey" }));
		expect(await screen.findByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		expect(screen.queryByText("CODE-1")).toBeNull();
		expect(calls.find((call) => call.path === "/auth/account/password/setup")?.body).toEqual({});

		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "short" } });
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add password" }));
		expect(await screen.findByText("Use at least 8 characters for the password.")).toBeTruthy();
		expect(attempts).toBe(0);

		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "a good password" } });
		fireEvent.click(screen.getByRole("button", { name: "Add password" }));
		expect(await screen.findByText(/That second-factor code is not valid/)).toBeTruthy();
		expect(screen.getByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		expect(screen.queryByText("CODE-1")).toBeNull();

		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "654321" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add password" }));
		expect(await screen.findByText("CODE-1")).toBeTruthy();
		expect(screen.getByText("CODE-2")).toBeTruthy();
		expect(await screen.findByText("Password added.")).toBeTruthy();
		expect(screen.getByRole("button", { name: "Change password" })).toBeTruthy();
		expect(screen.getByText("Authenticator app is set up.")).toBeTruthy();
		expect(screen.getByText("Laptop")).toBeTruthy();
		const confirms = calls.filter((call) => call.path === "/auth/account/password/confirm");
		expect(confirms[0]?.body).toEqual({ password: "a good password", code: "123456" });
		expect(confirms[1]?.body).toEqual({ password: "a good password", code: "654321" });
	});

	it("keeps what a password action said when the account is read again", async () => {
		fakePasskeys();
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Laptop",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		let current = account({
			passkeys: [passkey],
			has_password: false,
			totp: { configured: false, confirmed: false },
			recovery_codes_left: 0,
		});
		let reads = 0;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				reads += 1;
				return answer(200, current);
			}
			if (call.path === "/auth/account/password/setup") {
				return answer(200, { secret: "JBSWY3DPEHPK3PXP" });
			}
			if (call.path === "/auth/account/password/confirm") {
				current = account({
					passkeys: [passkey],
					has_password: true,
					totp: { configured: true, confirmed: true },
					recovery_codes_left: 1,
				});
				return answer(200, { added: true, recovery_codes: ["CODE-1"] });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Add a password" }));
		await screen.findByText("JBSWY3DPEHPK3PXP");

		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "short" } });
		fireEvent.change(screen.getByLabelText("Code from your authenticator app"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add password" }));
		expect(await screen.findByText("Use at least 8 characters for the password.")).toBeTruthy();

		const before = reads;
		act(() => {
			publishChange({ workspace: "default", kind: "person_session", resource: "user:alice" });
		});
		await waitFor(() => expect(reads).toBeGreaterThan(before));
		expect(screen.getByText("Use at least 8 characters for the password.")).toBeTruthy();

		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "a good password" } });
		fireEvent.click(screen.getByRole("button", { name: "Add password" }));
		expect(await screen.findByText("Password added.")).toBeTruthy();

		const afterAdd = reads;
		act(() => {
			publishChange({ workspace: "default", kind: "person_session", resource: "user:alice" });
		});
		await waitFor(() => expect(reads).toBeGreaterThan(afterAdd));
		expect(screen.getByText("Password added.")).toBeTruthy();
		expect(calls.some((call) => call.path === "/auth/account/password/confirm")).toBe(true);
	});

	it("cancels adding a password, and says when the account already has one", async () => {
		fakePasskeys();
		const passkey = {
			id: "p1",
			credential_id: "cred-1",
			name: "Laptop",
			transports: ["internal"],
			rp_id: "localhost",
			sign_count: 1,
			created_at: "2026-01-01T00:00:00Z",
			last_used_at: null,
		};
		const current = account({
			passkeys: [passkey],
			has_password: false,
			totp: { configured: false, confirmed: false },
			recovery_codes_left: 0,
		});
		let confirmed = false;
		let refuse = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.path === "/auth/account/password/setup") {
				if (refuse) {
					return answer(403, {
						message: "This account already has a password",
						hint: "Change it on the Account page instead.",
					});
				}
				if (!confirmed) {
					return answer(403, {
						code: "confirmation_required",
						message: "Confirm it's you before changing how you sign in",
					});
				}
				return answer(200, { secret: "JBSWY3DPEHPK3PXP" });
			}
			if (call.path === "/auth/account/confirm/options") {
				return answer(200, {
					password: false,
					totp: false,
					passkeys: [passkey],
					passkey: { challenge: "c" },
				});
			}
			if (call.path === "/auth/account/confirm") {
				confirmed = true;
				return answer(200, { confirmed: true });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Add a password" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));
		await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
		expect(screen.queryByText(/Confirm it's you before/)).toBeNull();
		expect(screen.queryByText(/Use at least 8 characters/)).toBeNull();
		expect(screen.queryByText("JBSWY3DPEHPK3PXP")).toBeNull();

		fireEvent.click(screen.getByRole("button", { name: "Add a password" }));
		const again = await screen.findByRole("dialog");
		fireEvent.click(within(again).getByRole("button", { name: "Use a passkey" }));
		expect(await screen.findByText("JBSWY3DPEHPK3PXP")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		expect(screen.queryByText("JBSWY3DPEHPK3PXP")).toBeNull();
		expect(screen.getByRole("button", { name: "Add a password" })).toBeTruthy();

		refuse = true;
		fireEvent.click(screen.getByRole("button", { name: "Add a password" }));
		expect(await screen.findByText(/This account already has a password/)).toBeTruthy();
		expect(screen.queryByText("JBSWY3DPEHPK3PXP")).toBeNull();
	});

	it("replaces a confirmed second factor after confirmation", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/totp/setup") {
				return answer(200, {
					secret: "NEWSECRET",
					recovery_codes: ["NEW-CODE-1"],
				});
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "Replace second factor" }));
		expect(await screen.findByText("NEWSECRET")).toBeTruthy();
		expect(screen.queryByText("NEW-CODE-1")).toBeNull();
		expect(calls.find((call) => call.path === "/auth/account/totp/setup")?.body).toEqual({});
	});

	it("ends one session and all others, and signing out this session goes to login", async () => {
		const other = {
			id: "s2",
			ip: "127.0.0.2",
			user_agent: "Phone",
			created_at: "2026-01-01T00:00:00Z",
			last_seen_at: "2026-01-01T01:00:00Z",
			expires_at: "2026-01-01T12:00:00Z",
			current: false,
			signed_in_with: null,
		};
		let current = account({
			sessions: [...account().sessions, other],
		});
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.path === "/auth/account/sessions/sign-out-others") {
				current = account({ sessions: account().sessions });
				return answer(200, { ended_sessions: 1 });
			}
			if (call.method === "DELETE" && call.path.startsWith("/auth/account/sessions/")) {
				return new Response(null, { status: 204 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		const endButtons = await screen.findAllByRole("button", { name: "End session" });
		expect(endButtons).toHaveLength(2);
		fireEvent.click(endButtons[1] as HTMLElement);
		const firstDialog = await screen.findByRole("dialog");
		fireEvent.click(within(firstDialog).getByRole("button", { name: "End session" }));
		await waitFor(() => {
			expect(calls.some((call) => call.path === "/auth/account/sessions/s2")).toBe(true);
		});

		fireEvent.click(screen.getByRole("button", { name: "End all other sessions" }));
		fireEvent.click(await screen.findByRole("button", { name: "End others" }));
		expect(await screen.findByText("Ended 1 other session.")).toBeTruthy();
	});

	it("ending this session signs the browser out", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.method === "DELETE" && call.path === "/auth/account/sessions/s1") {
				return new Response(null, { status: 204 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.click(await screen.findByRole("button", { name: "End session" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(within(dialog).getByRole("button", { name: "End session" }));
		await waitFor(() => {
			expect(session.getState().state).toBe("signed-out");
		});
	});

	it("makes a token, shows it once, and revokes one after asking", async () => {
		const token = {
			id: "t1",
			name: "Laptop",
			prefix: "udl_pat_12345678",
			scopes: ["read"],
			workspaces: null,
			created_at: "2026-01-01T00:00:00Z",
			expires_at: "2026-04-01T00:00:00Z",
			last_used_at: null,
		};
		let current = account({ tokens: [token] });
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, current);
			}
			if (call.path === "/auth/account/tokens" && call.method === "POST") {
				return answer(200, { token: "udl_pat_secretvalue", access_token: token });
			}
			if (call.method === "DELETE" && call.path === "/auth/account/tokens/t1") {
				current = account({ tokens: [] });
				return new Response(null, { status: 204 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		await screen.findByLabelText("Token name");
		const endDate = screen.getByLabelText("End date") as HTMLInputElement;
		const now = new Date();
		expect(endDate.min).toBe(tokenMinDate(now));
		expect(endDate.max).toBe(tokenMaxDate(now));
		fireEvent.change(screen.getByLabelText("Token name"), {
			target: { value: "New token" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Make token" }));
		expect(await screen.findByText("udl_pat_secretvalue")).toBeTruthy();
		expect(screen.getByText(/will not be shown again/)).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/account/tokens")?.body).toEqual({
			name: "New token",
			scopes: ["read"],
			workspaces: null,
			expires_at: null,
		});

		const revoke = screen.getAllByRole("button", { name: "Revoke token" })[0] as HTMLElement;
		fireEvent.click(revoke);
		const dialog = await screen.findByRole("dialog");
		expect(dialog.textContent).toContain('Revoke the token "Laptop"');
		fireEvent.click(within(dialog).getByRole("button", { name: "Revoke token" }));
		await waitFor(() => {
			expect(calls.some((call) => call.method === "DELETE")).toBe(true);
		});
	});

	it("shows the server's words when a token cannot be made", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/tokens") {
				return answer(400, { detail: "Token name is already taken" });
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices") {
				return answer(200, { notices: [], unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.change(await screen.findByLabelText("Token name"), {
			target: { value: "dup" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Make token" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"Token name is already taken",
		);
	});

	it("shows the plain edges of an account: no email, no workspaces, no password, no second factor", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(
					200,
					account({
						user: { ...account().user, display_name: "", email: null },
						memberships: [],
						passkeys: [
							{
								id: "p1",
								credential_id: "cred-1",
								name: "Old",
								transports: [],
								rp_id: "localhost",
								sign_count: 0,
								created_at: "not-a-date",
								last_used_at: "also-not-a-date",
							},
						],
						has_password: false,
						recovery_codes_left: 0,
						totp: { configured: false, confirmed: false },
						sessions: [
							{
								id: "s1",
								ip: "127.0.0.1",
								user_agent: "",
								created_at: "bad",
								last_seen_at: "bad",
								expires_at: "bad",
								current: true,
								signed_in_with: null,
							},
						],
						tokens: [
							{
								id: "t1",
								name: "T",
								prefix: "p",
								scopes: ["read"],
								workspaces: [],
								created_at: "bad",
								expires_at: "bad",
								last_used_at: "bad",
							},
						],
					}),
				);
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByText("No workspaces yet.")).toBeTruthy();
		expect(screen.queryByText("Second factor")).toBeNull();
		expect(screen.queryByText("No authenticator app is set up.")).toBeNull();
		expect(screen.getByText(/This account has no password/)).toBeTruthy();
		expect(screen.getByText("Unknown device")).toBeTruthy();
		expect(screen.getByText(/No workspaces · ends/)).toBeTruthy();
		expect(screen.getByText(/last used also-not-a-date/)).toBeTruthy();
		expect(screen.getByText(/Last used bad/)).toBeTruthy();
	});

	it("asks for a passkey name, refuses a browser without passkeys, and keeps a cancelled removal", async () => {
		fakePasskeys();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		fireEvent.change(await screen.findByLabelText("Passkey name"), { target: { value: " " } });
		fireEvent.click(screen.getByRole("button", { name: "Add a passkey" }));
		expect(await screen.findByText("Enter a name for the passkey.")).toBeTruthy();

		noPasskeys();
		fireEvent.click(screen.getByRole("button", { name: "Add a passkey" }));
		expect(await screen.findByText("This browser can't use passkeys.")).toBeTruthy();

		fakePasskeys();
		Object.defineProperty(navigator, "credentials", {
			value: {
				create: vi.fn(async () => {
					throw new DOMException("already registered", "InvalidStateError");
				}),
				get: vi.fn(),
			},
			configurable: true,
		});
		fireEvent.change(screen.getByLabelText("Passkey name"), { target: { value: "New" } });
		fireEvent.click(screen.getByRole("button", { name: "Add a passkey" }));
		expect(await screen.findByText(/already has a passkey/)).toBeTruthy();

		// (A passkey that exists may be removed only after asking; saying no sends nothing.)
		expect(calls.some((call) => call.method === "DELETE")).toBe(false);
	});

	it("checks the password fields and reports exactly one other session ended", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/password") {
				return answer(200, { ended_sessions: 1 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		await screen.findByText("Alice");
		fireEvent.click(screen.getByRole("button", { name: "Change password" }));
		expect(await screen.findByText("Enter a new password.")).toBeTruthy();
		expect(calls.some((call) => call.path === "/auth/account/password")).toBe(false);

		fireEvent.change(screen.getByLabelText("New password"), { target: { value: "new" } });
		fireEvent.click(screen.getByRole("button", { name: "Change password" }));
		expect(await screen.findByText("Password changed. 1 other session ended.")).toBeTruthy();
	});

	it("submits the latest end date the picker allows, and that date is within the server's year", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/tokens") {
				return answer(200, {
					token: "udl_pat_secretvalue",
					access_token: {
						id: "t1",
						name: "Latest",
						prefix: "p",
						scopes: ["read"],
						workspaces: null,
						created_at: "2026-01-01T00:00:00Z",
						expires_at: "2027-04-01T00:00:00Z",
						last_used_at: null,
					},
				});
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		await screen.findByLabelText("Token name");
		const maxEnd = (screen.getByLabelText("End date") as HTMLInputElement).max;
		const now = new Date();
		fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "Latest" } });
		fireEvent.change(screen.getByLabelText("End date"), { target: { value: maxEnd } });
		fireEvent.click(screen.getByRole("button", { name: "Make token" }));
		expect(await screen.findByText("udl_pat_secretvalue")).toBeTruthy();
		const body = calls.find((call) => call.path === "/auth/account/tokens")?.body as {
			expires_at: string;
		};
		expect(body.expires_at).toBe(tokenExpiresAt(maxEnd, now));
		expect(new Date(body.expires_at).getTime()).toBeLessThanOrEqual(
			now.getTime() + 365 * 24 * 60 * 60 * 1000,
		);
	});

	it("works out the last end date across a leap day, and caps a later day at one year", () => {
		const now = new Date(2027, 2, 1, 12, 0, 0);
		expect(tokenMaxDate(now)).toBe("2028-02-28");
		const latest = tokenExpiresAt(tokenMaxDate(now), now);
		expect(latest).toBe(new Date(2028, 1, 28, 23, 59, 59).toISOString());
		expect(new Date(latest as string).getTime()).toBeLessThanOrEqual(
			now.getTime() + 365 * 24 * 60 * 60 * 1000,
		);
		expect(tokenExpiresAt("2028-03-05", now)).toBe(
			new Date(now.getTime() + 365 * 24 * 60 * 60 * 1000).toISOString(),
		);
	});

	it("checks a token's name, permissions and end date, and can copy or dismiss it", async () => {
		const writeText = vi.fn(async () => undefined);
		Object.defineProperty(navigator, "clipboard", {
			value: { writeText },
			configurable: true,
		});
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/tokens") {
				return answer(200, {
					token: "udl_pat_secretvalue",
					access_token: {
						id: "t1",
						name: "New",
						prefix: "p",
						scopes: ["read"],
						workspaces: ["default"],
						created_at: "2026-01-01T00:00:00Z",
						expires_at: "2026-04-01T00:00:00Z",
						last_used_at: null,
					},
				});
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		await screen.findByText("Alice");
		expect(screen.getByText(/Empty: 90 days; at most a year/)).toBeTruthy();
		expect(screen.getByRole("radio", { name: "All my workspaces" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Make token" }));
		expect(await screen.findByText("Enter a name for the token.")).toBeTruthy();

		fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "New" } });
		fireEvent.click(screen.getByRole("radio", { name: "Read and write" }));
		fireEvent.click(screen.getByRole("radio", { name: "Only these" }));
		fireEvent.click(screen.getByRole("button", { name: "Make token" }));
		expect(await screen.findByText("Choose at least one workspace for the token.")).toBeTruthy();
		expect(calls.some((call) => call.path === "/auth/account/tokens")).toBe(false);

		const now = new Date();
		const endDate = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 2);
		const end = `${endDate.getFullYear()}-${String(endDate.getMonth() + 1).padStart(2, "0")}-${String(
			endDate.getDate(),
		).padStart(2, "0")}`;
		fireEvent.change(screen.getByLabelText("End date"), { target: { value: end } });
		fireEvent.click(screen.getByRole("checkbox", { name: "default" }));
		fireEvent.click(screen.getByRole("button", { name: "Make token" }));
		expect(await screen.findByText("udl_pat_secretvalue")).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/account/tokens")?.body).toEqual({
			name: "New",
			scopes: ["read", "write"],
			workspaces: ["default"],
			expires_at: new Date(`${end}T23:59:59`).toISOString(),
		});
		fireEvent.click(screen.getByRole("button", { name: "Copy token" }));
		expect(writeText).toHaveBeenCalledWith("udl_pat_secretvalue");
		expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Dismiss" }));
		expect(screen.queryByText("udl_pat_secretvalue")).toBeNull();
	});

	it("makes a token for all workspaces with everything, and says when it could not be copied", async () => {
		Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/tokens") {
				return answer(200, {
					token: "udl_pat_secretvalue",
					access_token: {
						id: "t1",
						name: "Wide",
						prefix: "p",
						scopes: ["read", "write", "admin"],
						workspaces: null,
						created_at: "2026-01-01T00:00:00Z",
						expires_at: "2026-04-01T00:00:00Z",
						last_used_at: null,
					},
				});
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			if (call.path === "/hub/notices") {
				return answer(200, { notices: [], unseen: 0 });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		await screen.findByText("Alice");
		fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "Wide" } });
		fireEvent.click(screen.getByRole("radio", { name: "Everything (admin included)" }));
		fireEvent.click(screen.getByRole("button", { name: "Make token" }));
		expect(await screen.findByText("udl_pat_secretvalue")).toBeTruthy();
		expect(calls.find((call) => call.path === "/auth/account/tokens")?.body).toEqual({
			name: "Wide",
			scopes: ["read", "write", "admin"],
			workspaces: null,
			expires_at: null,
		});
		fireEvent.click(screen.getByRole("button", { name: "Copy token" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("Could not copy"),
		);
	});

	it("signs the browser out when the account says the session is gone", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account") {
				return answer(401, { message: "Sign in required" });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByLabelText("Handle or email")).toBeTruthy();
		expect(usePeople.getState().viewer).toBe("unknown");
	});
});

describe("the hub's generated pages (32.10)", () => {
	const HINTS = {
		read_only: true,
		destructive: false,
		idempotent: true,
		open_world: false,
		admin: false,
		mcp: true,
	};

	function op(
		name: string,
		title: string,
		view: "list" | "form" = "form",
		extra: Partial<GeneratedOperation> = {},
	): GeneratedOperation {
		return {
			name,
			title,
			summary: "",
			description: "",
			hints: HINTS,
			ui: { group: null, order: 0, view, icon: null, hidden: false, confirm_field: null },
			method: null,
			path: null,
			request_schema: {},
			response_schema: {},
			...extra,
		};
	}

	function page(
		name: string,
		title: string,
		area: string | null,
		needs: "read" | "admin" | undefined,
		operations: readonly GeneratedOperation[],
	): GeneratedPlugin {
		return {
			name,
			kind: "udl.integrations",
			title,
			summary: "",
			has_ui_plugin: false,
			operations: [...operations],
			settings: null,
			accounts: null,
			event_types: [],
			area,
			section: "settings",
			...(needs === undefined ? {} : { needs }),
		};
	}

	function hubUI(): GeneratedUI {
		return {
			plugins: [
				page("hub-members", "Members", "people", "read", [
					op("list_users", "List users", "list", {
						method: "GET",
						path: "/hub/users",
						request_schema: {
							type: "object",
							properties: {
								workspace: {
									anyOf: [{ type: "string" }, { type: "null" }],
									title: "Workspace",
									"x-udl-ui": {
										widget: "workspace",
										label: "Workspace",
										placeholder: "default",
										help: "Leave empty for every user on the hub (hub admins only).",
									},
								},
							},
						},
						response_schema: {
							type: "object",
							properties: {
								users: {
									type: "array",
									items: {
										type: "object",
										properties: {
											handle: { type: "string", title: "Handle" },
											display_name: { type: "string", title: "Name" },
										},
									},
								},
							},
						},
					}),
					op("set_membership", "Set membership"),
					op("remove_member", "Remove member"),
				]),
				page("hub-invitations", "Invitations", "people", "admin", [
					op("invite_user", "Invite a person"),
					op("list_invites", "List invitations", "list"),
					op("revoke_invite", "Revoke an invitation"),
				]),
				page("hub-tokens", "Tokens", null, "read", [
					op("list_tokens", "List tokens", "list", {
						method: "GET",
						path: "/hub/tokens",
						response_schema: {
							type: "object",
							properties: {
								tokens: {
									type: "array",
									items: {
										type: "object",
										properties: { id: { type: "string" }, name: { type: "string" } },
									},
								},
							},
						},
					}),
					op("create_token", "Create a token", "form", {
						method: "POST",
						path: "/hub/tokens",
						request_schema: {
							type: "object",
							properties: {
								name: { type: "string", title: "Name", "x-udl-ui": { label: "Name" } },
								workspaces: {
									anyOf: [{ type: "array", items: { type: "string" } }, { type: "null" }],
									title: "Workspaces",
									"x-udl-ui": {
										widget: "workspaces",
										label: "Workspaces",
										help: "Leave empty for all your workspaces.",
									},
								},
							},
						},
						response_schema: {
							type: "object",
							properties: {
								token: { type: "string", title: "Token" },
								access_token: {
									type: "object",
									properties: { id: { type: "string" }, name: { type: "string" } },
								},
							},
						},
					}),
					op("revoke_token", "Revoke a token"),
					op("list_my_sessions", "List sessions", "list"),
					op("revoke_session", "End a session"),
					op("list_oauth_grants", "List OAuth grants", "list"),
					op("revoke_oauth_grant", "Revoke an OAuth grant"),
				]),
				page("hub-admin", "Hub", "hub", "admin", [
					op("get_user", "Get a user"),
					op("disable_user", "Disable a user"),
					op("enable_user", "Enable a user"),
					op("set_hub_admin", "Make a hub admin"),
					op("list_sign_in_locks", "Sign-in locks", "list"),
					op("reset_sign_in_lock", "Reset a sign-in lock"),
					op("list_oauth_clients", "List OAuth programs", "list"),
					op("set_oauth_client", "Approve or refuse a program"),
					op("delete_oauth_client", "Delete a program"),
				]),
			],
		};
	}

	function installHubUI(): void {
		const ui = hubUI();
		setGenerated(ui, null);
		registerGenerated(ui);
	}

	function hubAccount(overrides: Partial<Account> = {}) {
		return serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account(overrides));
			}
			return answer(200, EMPTY);
		});
	}

	it("waits for the generated pages before landing a person on one after signing in", async () => {
		let release: () => void = () => {};
		const gate = new Promise<void>((resolve) => {
			release = resolve;
		});
		let signedIn = false;
		const ui = hubUI();
		const calls = serve(async (call) => {
			if (call.path === "/ui/generated.json") {
				await gate;
				return answer(200, ui);
			}
			if (call.path === "/ui/plugins.json") {
				return answer(200, { plugins: [], problems: [] });
			}
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["people"], manages: [] }));
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		void loadGeneratedOnce();
		const router = draw("/ui/login");

		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		await waitFor(() =>
			expect(calls.some((call) => call.path === "/ui/generated.json")).toBe(true),
		);
		expect(router.state.location.pathname).not.toMatch(/\/p\/hub-members\/?$/);
		release();
		await waitFor(() => expect(router.state.location.pathname).toMatch(/\/p\/hub-members\/?$/));
		expect(await screen.findByRole("heading", { name: "Members" })).toBeTruthy();
	});

	it("lands a person on Account when the generated pages cannot be read", async () => {
		let signedIn = false;
		serve((call) => {
			if (call.path === "/ui/generated.json") {
				return answer(500, { message: "down" });
			}
			if (call.path === "/ui/plugins.json") {
				return answer(200, { plugins: [], problems: [] });
			}
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["people"], manages: [] }));
			}
			if (call.path === "/session/workspaces" && !signedIn) {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		void loadGeneratedOnce();
		const router = draw("/ui/login");

		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		await waitFor(() => expect(router.state.location.pathname.endsWith("/account")).toBe(true));
	});

	it("gives a guest the open tokens page and Account, and refuses the members page", async () => {
		installHubUI();
		hubAccount({ reads: [], manages: [] });
		draw("/ui/p/hub-members/");
		expect(await screen.findByText("Your role doesn't include this page.")).toBeTruthy();
		expect(screen.getAllByRole("link", { name: "Tokens" }).length).toBeGreaterThan(0);
		expect(screen.getAllByRole("link", { name: "Account" }).length).toBeGreaterThan(0);
		expect(screen.queryByRole("link", { name: "Members" })).toBeNull();
		expect(screen.queryByRole("link", { name: "Invitations" })).toBeNull();
		expect(screen.queryByRole("link", { name: "Hub" })).toBeNull();
	});

	it("opens the tokens page for a guest, since it reads no area of its own", async () => {
		installHubUI();
		hubAccount({ reads: [], manages: [] });
		draw("/ui/p/hub-tokens/");
		expect(await screen.findByRole("heading", { name: "Tokens" })).toBeTruthy();
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
	});

	it("shows a member Members and Tokens, and refuses Invitations and the Hub page", async () => {
		installHubUI();
		hubAccount({ reads: ["people"], manages: [] });
		draw("/ui/p/hub-members/");
		expect(await screen.findByRole("heading", { name: "Members" })).toBeTruthy();
		expect(screen.getAllByRole("link", { name: "Tokens" }).length).toBeGreaterThan(0);
		expect(screen.queryByRole("link", { name: "Invitations" })).toBeNull();
		expect(screen.queryByRole("link", { name: "Hub" })).toBeNull();
		cleanup();
		draw("/ui/p/hub-invitations/");
		expect(await screen.findByText("Your role doesn't include this page.")).toBeTruthy();
		cleanup();
		draw("/ui/p/hub-admin/");
		expect(await screen.findByText("Your role doesn't include this page.")).toBeTruthy();
	});

	it("shows an admin Invitations too, through manages, but not the Hub page", async () => {
		installHubUI();
		hubAccount({ reads: ["people", "hub"], manages: ["people"] });
		draw("/ui/p/hub-invitations/");
		expect(await screen.findByRole("heading", { name: "Invitations" })).toBeTruthy();
		expect(screen.getAllByRole("link", { name: "Members" }).length).toBeGreaterThan(0);
		expect(screen.getAllByRole("link", { name: "Tokens" }).length).toBeGreaterThan(0);
		expect(screen.queryByRole("link", { name: "Hub" })).toBeNull();
		cleanup();
		draw("/ui/p/hub-admin/");
		expect(await screen.findByText("Your role doesn't include this page.")).toBeTruthy();
	});

	it("shows a workspace owner the same pages as an admin", async () => {
		installHubUI();
		hubAccount({
			user: { ...account().user, default_workspace: "default" },
			memberships: [{ workspace: "default", role: "owner" }],
			reads: ["downloads", "people", "orch"],
			manages: ["downloads", "people", "orch"],
		});
		draw("/ui/p/hub-invitations/");
		expect(await screen.findByRole("heading", { name: "Invitations" })).toBeTruthy();
		expect(screen.queryByRole("link", { name: "Hub" })).toBeNull();
	});

	it("shows a hub admin all four pages, the Hub page included", async () => {
		installHubUI();
		hubAccount({
			user: { ...account().user, hub_admin: true },
			reads: ["people", "hub"],
			manages: ["people", "hub"],
		});
		draw("/ui/p/hub-admin/");
		expect(await screen.findByRole("heading", { name: "Hub" })).toBeTruthy();
		for (const name of ["Members", "Invitations", "Tokens", "Hub", "Account"]) {
			expect(screen.getAllByRole("link", { name }).length).toBeGreaterThan(0);
		}
	});

	it("shows the API key's owner every page", async () => {
		installHubUI();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(401, { message: "no" });
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		usePeople.setState({ available: true, viewer: "key", hubAdmin: false });
		draw("/ui/p/hub-invitations/");
		expect(await screen.findByRole("heading", { name: "Invitations" })).toBeTruthy();
		for (const name of ["Members", "Invitations", "Tokens", "Hub"]) {
			expect(screen.getAllByRole("link", { name }).length).toBeGreaterThan(0);
		}
	});

	it("lands a person who only manages people on the invitations page", async () => {
		installHubUI();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: [], manages: ["people"] }));
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		const router = draw("/ui/login");
		await waitFor(() => expect(router.state.location.pathname).toMatch(/\/p\/hub-invitations\/?$/));
		expect(await screen.findByRole("heading", { name: "Invitations" })).toBeTruthy();
	});

	it("shows a new token once in the result and keeps it out of the list, the store and the address", async () => {
		installHubUI();
		const secret = "udl_pat_supersecret123";
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(200, account({ reads: ["people"] }));
			}
			if (call.path === "/hub/tokens" && call.method === "POST") {
				return answer(201, {
					token: secret,
					access_token: { id: "t1", name: "laptop-cli" },
				});
			}
			if (call.path === "/hub/tokens" && call.method === "GET") {
				return answer(200, {
					tokens: [{ id: "t1", name: "laptop-cli", prefix: "udl_pat_12345678" }],
				});
			}
			return answer(200, {});
		});
		draw("/ui/p/hub-tokens/");
		expect(await screen.findByText("laptop-cli")).toBeTruthy();
		const name = await screen.findByLabelText("Name");
		fireEvent.change(name, { target: { value: "laptop-cli" } });
		const card = name.closest("article");
		expect(card).not.toBeNull();
		fireEvent.click(within(card as HTMLElement).getByRole("button", { name: "Run" }));
		expect(await screen.findByText(new RegExp(secret))).toBeTruthy();
		expect(calls.some((call) => call.path === "/hub/tokens" && call.method === "POST")).toBe(true);
		expect(JSON.stringify(localStorage)).not.toContain(secret);
		expect(window.location.href).not.toContain(secret);
		cleanup();
		draw("/ui/p/hub-tokens/");
		expect(await screen.findByText("laptop-cli")).toBeTruthy();
		expect(screen.queryByText(new RegExp(secret))).toBeNull();
	});

	it("shows a member their own workspace's people without a refusal", async () => {
		installHubUI();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ reads: ["people"], manages: [] }));
			}
			if (call.path === "/hub/users" && call.method === "GET") {
				expect(call.query.get("workspace")).toBe("default");
				return answer(200, { users: [{ handle: "bob", display_name: "Bob" }] });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-members/");
		expect(await screen.findByText("Bob")).toBeTruthy();
		expect(screen.queryByRole("alert")).toBeNull();
		expect(screen.queryByText("Your role doesn't include this page.")).toBeNull();
		expect(screen.getByLabelText("Workspace")).toHaveProperty("tagName", "SELECT");
		expect(
			calls.some((call) => call.path === "/hub/users" && call.query.get("workspace") === "default"),
		).toBe(true);
	});

	it("lets a person with two workspaces switch the workspace the list shows", async () => {
		installHubUI();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(
					200,
					account({
						user: { ...account().user, default_workspace: "alpha" },
						memberships: [
							{ workspace: "alpha", role: "member" },
							{ workspace: "beta", role: "member" },
						],
						reads: ["people"],
						manages: [],
					}),
				);
			}
			if (call.path === "/hub/users" && call.method === "GET") {
				const workspace = call.query.get("workspace");
				return answer(200, {
					users: [
						workspace === "beta"
							? { handle: "carol", display_name: "Carol" }
							: { handle: "bob", display_name: "Bob" },
					],
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-members/");
		expect(await screen.findByText("Bob")).toBeTruthy();
		const workspace = screen.getByLabelText("Workspace") as HTMLSelectElement;
		expect(workspace.value).toBe("alpha");
		expect([...workspace.options].map((option) => option.value)).toEqual(["alpha", "beta"]);
		fireEvent.change(workspace, { target: { value: "beta" } });
		fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
		expect(await screen.findByText("Carol")).toBeTruthy();
		expect(screen.queryByText("Bob")).toBeNull();
	});

	it("asks for the first membership when the default workspace is no longer one of them", async () => {
		installHubUI();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(
					200,
					account({
						user: { ...account().user, default_workspace: "a" },
						memberships: [{ workspace: "b", role: "member" }],
						reads: ["people"],
						manages: [],
					}),
				);
			}
			if (call.path === "/hub/users" && call.method === "GET") {
				expect(call.query.get("workspace")).toBe("b");
				return answer(200, { users: [{ handle: "bob", display_name: "Bob" }] });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-members/");
		expect(await screen.findByText("Bob")).toBeTruthy();
		const workspace = screen.getByLabelText("Workspace") as HTMLSelectElement;
		expect(workspace.value).toBe("b");
		expect([...workspace.options].map((option) => option.value)).toEqual(["b"]);
		expect(
			calls.some((call) => call.path === "/hub/users" && call.query.get("workspace") === "b"),
		).toBe(true);
	});

	it("lets a hub admin empty the workspace field for the whole hub", async () => {
		installHubUI();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(
					200,
					account({
						user: { ...account().user, hub_admin: true },
						reads: ["people", "hub"],
						manages: ["people", "hub"],
					}),
				);
			}
			if (call.path === "/hub/users" && call.method === "GET") {
				const workspace = call.query.get("workspace");
				return answer(200, {
					users:
						workspace === null
							? [{ handle: "everyone", display_name: "Everyone" }]
							: [{ handle: "bob", display_name: "Bob" }],
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-members/");
		expect(await screen.findByText("Bob")).toBeTruthy();
		const workspace = screen.getByLabelText("Workspace") as HTMLInputElement;
		expect(workspace.tagName).toBe("INPUT");
		expect(workspace.value).toBe("default");
		fireEvent.change(workspace, { target: { value: "" } });
		fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
		expect(await screen.findByText("Everyone")).toBeTruthy();
		const last = calls.filter((call) => call.path === "/hub/users").at(-1);
		expect(last?.query.has("workspace")).toBe(false);
	});

	it("gives the API key a text workspace field starting at default that can be emptied", async () => {
		installHubUI();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account") {
				return answer(401, { message: "no" });
			}
			if (call.path === "/hub/users" && call.method === "GET") {
				return answer(200, { users: [{ handle: "all", display_name: "All" }] });
			}
			return answer(200, EMPTY);
		});
		session.setState({ state: "signed-in" });
		usePeople.setState({ available: true, viewer: "key", hubAdmin: false });
		draw("/ui/p/hub-members/");
		expect(await screen.findByText("All")).toBeTruthy();
		const workspace = screen.getByLabelText("Workspace") as HTMLInputElement;
		expect(workspace.value).toBe("default");
		expect(
			calls.some((call) => call.path === "/hub/users" && call.query.get("workspace") === "default"),
		).toBe(true);
		fireEvent.change(workspace, { target: { value: "" } });
		fireEvent.click(screen.getByRole("button", { name: "Refresh" }));
		await waitFor(() => expect(calls.filter((call) => call.path === "/hub/users")).toHaveLength(2));
		expect(
			calls
				.filter((call) => call.path === "/hub/users")
				.at(-1)
				?.query.has("workspace"),
		).toBe(false);
	});

	it("makes a token from the generated page with one workspace ticked and sends it", async () => {
		installHubUI();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(
					200,
					account({
						user: { ...account().user, default_workspace: "alpha" },
						memberships: [
							{ workspace: "alpha", role: "member" },
							{ workspace: "beta", role: "member" },
						],
						reads: [],
						manages: [],
					}),
				);
			}
			if (call.path === "/hub/tokens" && call.method === "POST") {
				return answer(201, {
					token: "udl_pat_secret",
					access_token: { id: "t1", name: "laptop-cli" },
				});
			}
			if (call.path === "/hub/tokens" && call.method === "GET") {
				return answer(200, { tokens: [] });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-tokens/");
		const name = await screen.findByLabelText("Name");
		fireEvent.change(name, { target: { value: "laptop-cli" } });
		const card = name.closest("article") as HTMLElement;
		fireEvent.click(within(card).getByRole("checkbox", { name: "beta" }));
		fireEvent.click(within(card).getByRole("button", { name: "Run" }));
		await waitFor(() => expect(calls.some((call) => call.method === "POST")).toBe(true));
		expect(calls.find((call) => call.method === "POST")?.body).toEqual({
			name: "laptop-cli",
			workspaces: ["beta"],
		});
	});

	it("makes a token from the generated page with no workspace ticked and leaves the field out", async () => {
		installHubUI();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(
					200,
					account({
						user: { ...account().user, default_workspace: "alpha" },
						memberships: [
							{ workspace: "alpha", role: "member" },
							{ workspace: "beta", role: "member" },
						],
						reads: [],
						manages: [],
					}),
				);
			}
			if (call.path === "/hub/tokens" && call.method === "POST") {
				return answer(201, {
					token: "udl_pat_secret",
					access_token: { id: "t1", name: "laptop-cli" },
				});
			}
			if (call.path === "/hub/tokens" && call.method === "GET") {
				return answer(200, { tokens: [] });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-tokens/");
		const name = await screen.findByLabelText("Name");
		fireEvent.change(name, { target: { value: "laptop-cli" } });
		const card = name.closest("article") as HTMLElement;
		fireEvent.click(within(card).getByRole("button", { name: "Run" }));
		await waitFor(() => expect(calls.some((call) => call.method === "POST")).toBe(true));
		const body = calls.find((call) => call.method === "POST")?.body as Record<string, unknown>;
		expect(body).toEqual({ name: "laptop-cli" });
		expect("workspaces" in body).toBe(false);
	});

	it("shows locked accounts and addresses with a button to unlock each", async () => {
		const until = new Date(Date.now() + 12 * 60 * 1000).toISOString();
		let accounts = [{ user: "alice", until }];
		let addresses = [{ address: "203.0.113.1", until }];
		const ui: GeneratedUI = {
			plugins: [
				page("hub-admin", "Hub", "hub", "admin", [
					op("list_sign_in_locks", "Sign-in locks", "list", {
						method: "GET",
						path: "/hub/sign-in-locks",
					}),
					op("reset_sign_in_lock", "Reset a sign-in lock", "form", {
						method: "POST",
						path: "/hub/sign-in-locks/reset",
						ui: {
							group: null,
							order: 0,
							view: "form",
							icon: null,
							hidden: true,
							confirm_field: null,
						},
					}),
				]),
			],
		};
		setGenerated(ui, null);
		registerGenerated(ui);
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ reads: ["people"], manages: ["hub"] }));
			}
			if (call.path === "/hub/sign-in-locks" && call.method === "GET") {
				return answer(200, { accounts, addresses });
			}
			if (call.path === "/hub/sign-in-locks/reset" && call.method === "POST") {
				const body = call.body as Record<string, unknown>;
				if (typeof body.user === "string") {
					accounts = [];
					return answer(200, { user: body.user, address: null });
				}
				if (typeof body.address === "string") {
					addresses = [];
					return answer(200, { user: null, address: body.address });
				}
				return answer(200, { user: null, address: null });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-admin/");
		expect(await screen.findByText("Locked accounts")).toBeTruthy();
		expect(screen.getByText("Locked addresses")).toBeTruthy();
		expect(await screen.findByRole("button", { name: "Unlock alice" })).toBeTruthy();
		expect(screen.getByRole("button", { name: "Unlock 203.0.113.1" })).toBeTruthy();
		expect(screen.getAllByText("in 12 minutes")).toHaveLength(2);
		expect(screen.queryByText("Reset a sign-in lock")).toBeNull();
		const card = screen.getByText("Locked accounts").closest("article");
		expect(card?.querySelectorAll("article")).toHaveLength(0);

		fireEvent.click(screen.getByRole("button", { name: "Unlock alice" }));
		await waitFor(() =>
			expect(calls.some((call) => call.path === "/hub/sign-in-locks/reset")).toBe(true),
		);
		expect(calls.find((call) => call.path === "/hub/sign-in-locks/reset")?.body).toEqual({
			user: "alice",
		});
		await waitFor(() => expect(screen.queryByRole("button", { name: "Unlock alice" })).toBeNull());
		expect(screen.getByRole("button", { name: "Unlock 203.0.113.1" })).toBeTruthy();

		fireEvent.click(screen.getByRole("button", { name: "Unlock 203.0.113.1" }));
		await waitFor(() =>
			expect(screen.queryByRole("button", { name: "Unlock 203.0.113.1" })).toBeNull(),
		);
		expect(
			calls.filter((call) => call.path === "/hub/sign-in-locks/reset").map((call) => call.body),
		).toEqual([{ user: "alice" }, { address: "203.0.113.1" }]);
	});

	it("does not ask for sign-in locks for a person who is not a hub admin", async () => {
		installHubUI();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ reads: ["people"], manages: [] }));
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-members/");
		await waitFor(() => expect(calls.some((call) => call.path === "/auth/account")).toBe(true));
		expect(calls.some((call) => call.path === "/hub/sign-in-locks")).toBe(false);
	});

	it("shows an alert when the list of sign-in locks cannot be read", async () => {
		const ui: GeneratedUI = {
			plugins: [
				page("hub-admin", "Hub", "hub", "admin", [
					op("list_sign_in_locks", "Sign-in locks", "list", {
						method: "GET",
						path: "/hub/sign-in-locks",
					}),
				]),
			],
		};
		setGenerated(ui, null);
		registerGenerated(ui);
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ reads: ["people"], manages: ["hub"] }));
			}
			if (call.path === "/hub/sign-in-locks" && call.method === "GET") {
				return answer(500, {
					code: "error",
					message: "The list is unavailable",
					hint: "Try again",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-admin/");
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"The list is unavailableTry again",
		);
	});

	it("keeps the row and its button when an unlock fails, and clears the alert on a later success", async () => {
		const until = new Date(Date.now() + 12 * 60 * 1000).toISOString();
		let fail = true;
		const ui: GeneratedUI = {
			plugins: [
				page("hub-admin", "Hub", "hub", "admin", [
					op("list_sign_in_locks", "Sign-in locks", "list", {
						method: "GET",
						path: "/hub/sign-in-locks",
					}),
					op("reset_sign_in_lock", "Reset a sign-in lock", "form", {
						method: "POST",
						path: "/hub/sign-in-locks/reset",
						ui: {
							group: null,
							order: 0,
							view: "form",
							icon: null,
							hidden: true,
							confirm_field: null,
						},
					}),
				]),
			],
		};
		setGenerated(ui, null);
		registerGenerated(ui);
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account({ reads: ["people"], manages: ["hub"] }));
			}
			if (call.path === "/hub/sign-in-locks" && call.method === "GET") {
				return answer(200, { accounts: [{ user: "alice", until }], addresses: [] });
			}
			if (call.path === "/hub/sign-in-locks/reset" && call.method === "POST") {
				if (fail) {
					return answer(500, { code: "error", message: "Could not unlock", hint: null });
				}
				return answer(200, { user: "alice", address: null });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/p/hub-admin/");
		const button = await screen.findByRole("button", { name: "Unlock alice" });
		fireEvent.click(button);
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "Could not unlock");
		expect(screen.getByRole("button", { name: "Unlock alice" })).toBeTruthy();
		expect(screen.getByRole("button", { name: "Unlock alice" })).toHaveProperty("disabled", false);
		fail = false;
		fireEvent.click(screen.getByRole("button", { name: "Unlock alice" }));
		await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
	});
});
function fakeAssign() {
	const assign = vi.fn();
	vi.spyOn(window, "location", "get").mockReturnValue({
		...window.location,
		assign,
	} as Location);
	return assign;
}

describe("allowing a program to connect", () => {
	const request = (overrides: Record<string, unknown> = {}) => ({
		client_name: "Test app",
		redirect_host: "localhost:12345",
		local: true,
		workspaces: ["default", "acme"],
		scopes: ["read", "write"],
		approved: true,
		workspace: null,
		refusal: null,
		...overrides,
	});

	it("shows the program, host, workspaces and permissions, then stays on udl for a program here", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		const assign = fakeAssign();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc&state=xyz",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");

		expect(await screen.findByRole("heading", { name: "Allow Test app to connect?" })).toBeTruthy();
		expect(screen.getByText(/localhost:12345/)).toBeTruthy();
		expect(
			screen.getByText(
				/The program is on this machine\. Only allow this if you just started it yourself\./,
			),
		).toBeTruthy();
		const workspace = screen.getByLabelText("Workspace") as HTMLSelectElement;
		expect(workspace.value).toBe("default");
		expect(
			(screen.getByRole("radio", { name: "Read and change" }) as HTMLInputElement).checked,
		).toBe(true);
		expect((screen.getByRole("radio", { name: "Read" }) as HTMLInputElement).checked).toBe(false);
		fireEvent.click(screen.getByRole("radio", { name: "Read" }));
		expect((screen.getByRole("radio", { name: "Read" }) as HTMLInputElement).checked).toBe(true);
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		expect(await screen.findByRole("heading", { name: "Where is Test app running?" })).toBeTruthy();
		expect(assign).not.toHaveBeenCalled();
		const field = screen.getByLabelText("Address to paste into the terminal") as HTMLInputElement;
		expect(field.value).toBe("http://localhost:12345/callback?code=abc&state=xyz");
		expect(screen.getByText("On this computer")).toBeTruthy();
		expect(screen.getByText("On another computer, for example over SSH")).toBeTruthy();
		expect(screen.getByText(/Whoever has this address can connect as you/)).toBeTruthy();
		const link = screen.getByRole("link", {
			name: "Continue to Test app",
		}) as HTMLAnchorElement;
		expect(link.href).toBe("http://localhost:12345/callback?code=abc&state=xyz");
		expect(link.target).toBe("_blank");
		expect(link.rel).toBe("noopener noreferrer");
		expect(
			screen.getByText(/Did the page not load\? Then Test app runs on another computer/),
		).toBeTruthy();
		expect(calls.find((call) => call.method === "POST")?.body).toEqual({
			allow: true,
			workspace: "default",
			scopes: ["read"],
		});
	});

	it("sends a program at a web address back at once, as before", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-web");
		const assign = fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-web" && call.method === "GET") {
				return answer(
					200,
					request({ client_name: "Web app", redirect_host: "app.example", local: false }),
				);
			}
			if (call.path === "/auth/oauth/requests/req-web" && call.method === "POST") {
				return answer(200, {
					redirect_to: "https://app.example/callback?code=abc&state=xyz",
					expires_in: 60,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Web app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await waitFor(() => {
			expect(assign).toHaveBeenCalledWith("https://app.example/callback?code=abc&state=xyz");
		});
		expect(screen.queryByRole("heading", { name: "Where is Web app running?" })).toBeNull();
	});

	it("keeps the address out of the address bar, the history and the browser's storage", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		const historyBefore = window.history.length;
		fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=secret-code-123",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		expect(await screen.findByRole("heading", { name: "Where is Test app running?" })).toBeTruthy();
		expect(window.location.href).not.toContain("secret-code-123");
		expect(window.history.length).toBe(historyBefore);
		expect(localStorage.length).toBe(0);
		expect(sessionStorage.length).toBe(0);
		expect(JSON.stringify(localStorage)).not.toContain("secret-code-123");
		expect(JSON.stringify(sessionStorage)).not.toContain("secret-code-123");
	});

	it("copies the address and says when it has copied", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		const writeText = vi.fn(async () => undefined);
		Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
		fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await screen.findByRole("heading", { name: "Where is Test app running?" });
		fireEvent.click(screen.getByRole("button", { name: "Copy" }));
		expect(writeText).toHaveBeenCalledWith("http://localhost:12345/callback?code=abc");
		expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
	});

	it("selects the address instead when the clipboard may not be used", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
		fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await screen.findByRole("heading", { name: "Where is Test app running?" });
		const field = screen.getByLabelText("Address to paste into the terminal") as HTMLInputElement;
		fireEvent.click(screen.getByRole("button", { name: "Copy" }));
		expect(document.activeElement).toBe(field);
		expect(field.selectionStart).toBe(0);
		expect(field.selectionEnd).toBe(field.value.length);
		expect(screen.getByRole("alert").textContent).toContain("copy it by hand");
	});

	it("selects the address instead when the clipboard refuses the copy", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		const writeText = vi.fn(async () => {
			throw new Error("clipboard refused");
		});
		Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
		fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await screen.findByRole("heading", { name: "Where is Test app running?" });
		const field = screen.getByLabelText("Address to paste into the terminal") as HTMLInputElement;
		fireEvent.click(screen.getByRole("button", { name: "Copy" }));
		expect(writeText).toHaveBeenCalledWith("http://localhost:12345/callback?code=abc");
		await waitFor(() => {
			expect(screen.getByRole("alert").textContent).toContain("copy it by hand");
		});
		expect(document.activeElement).toBe(field);
		expect(field.selectionStart).toBe(0);
		expect(field.selectionEnd).toBe(field.value.length);
	});

	it("counts down how long the address works, then forgets it and says to start again", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		const assign = fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc",
					expires_in: 3,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await screen.findByRole("heading", { name: "Where is Test app running?" });
		expect(screen.getByText(/works for 0:03/)).toBeTruthy();
		await new Promise((resolve) => setTimeout(resolve, 1100));
		expect(await screen.findByText(/works for 0:02/)).toBeTruthy();
		await new Promise((resolve) => setTimeout(resolve, 2200));
		expect(
			await screen.findByText(/This sign-in took too long\. Start it again in Test app\./),
		).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Start again" })).toBeNull();
		expect(screen.queryByLabelText("Address to paste into the terminal")).toBeNull();
		expect(screen.queryByRole("link", { name: "Continue to Test app" })).toBeNull();
		expect(screen.queryByText("On another computer, for example over SSH")).toBeNull();
		expect(screen.queryByText("On this computer")).toBeNull();
		expect(document.body.textContent).not.toContain("code=abc");
		expect(assign).not.toHaveBeenCalled();
	});

	it("keeps the page for a refused program on this computer, with the answer to paste", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		const assign = fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?error=access_denied&state=xyz",
					expires_in: 0,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Don't allow" }));
		expect(await screen.findByRole("heading", { name: "Not allowed" })).toBeTruthy();
		expect(screen.getByText("Test app gets no access. You can close this page.")).toBeTruthy();
		expect(screen.queryByText(/Whoever has this address/)).toBeNull();
		expect(screen.queryByText("Almost done")).toBeNull();
		expect(assign).not.toHaveBeenCalled();
		const field = screen.getByLabelText("Address to paste into the terminal") as HTMLInputElement;
		expect(field.value).toBe("http://localhost:12345/callback?error=access_denied&state=xyz");
		expect(screen.queryByText(/works for/)).toBeNull();
		expect(screen.queryByText(/code=/)).toBeNull();
		const link = screen.getByRole("link", {
			name: "Continue to Test app",
		}) as HTMLAnchorElement;
		expect(link.href).toBe("http://localhost:12345/callback?error=access_denied&state=xyz");
	});

	it("forgets the address when the page is left", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-1" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		expect(await screen.findByRole("heading", { name: "Where is Test app running?" })).toBeTruthy();
		cleanup();
		expect(document.body.textContent).not.toContain("code=abc");
		expect(document.body.textContent).not.toContain("Where is Test app running?");
		vi.restoreAllMocks();
		window.history.replaceState({}, "", "/ui/authorize");
		expect(window.location.hash).toBe("");
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Authorization request" });
		expect(screen.queryByRole("heading", { name: "Where is Test app running?" })).toBeNull();
		expect(document.body.textContent).not.toContain("code=abc");
	});

	it("shows no alert when an allow confirmation is cancelled", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-cancel");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-cancel" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-cancel" && call.method === "POST") {
				return answer(403, { code: "confirmation_required", message: "Confirm it's you first" });
			}
			if (call.path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: true, passkeys: [], passkey: null });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(1));
		answerConfirmation(false);
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(0));
		await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
	});

	it("sends both scopes when Read and change is chosen", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-both");
		fakeAssign();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-both" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-both" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("radio", { name: "Read" }));
		fireEvent.click(screen.getByRole("radio", { name: "Read and change" }));
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await screen.findByRole("heading", { name: "Where is Test app running?" });
		const link = screen.getByRole("link", {
			name: "Continue to Test app",
		}) as HTMLAnchorElement;
		expect(link.href).toBe("http://localhost:12345/callback?code=abc");
		expect(calls.find((call) => call.method === "POST")?.body).toEqual({
			allow: true,
			workspace: "default",
			scopes: ["read", "write"],
		});
	});

	it("warns when the program is on another machine and Deny returns its answer", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-2");
		const assign = fakeAssign();
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-2" && call.method === "GET") {
				return answer(
					200,
					request({
						client_name: "Remote app",
						redirect_host: "evil.example",
						local: false,
						workspaces: ["default"],
						scopes: ["read"],
					}),
				);
			}
			if (call.path === "/auth/oauth/requests/req-2" && call.method === "POST") {
				return answer(200, { redirect_to: "https://evil.example/cb?error=access_denied" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");

		expect(await screen.findByText(/not on this machine/)).toBeTruthy();
		expect(screen.getByRole("alert").textContent).toContain("evil.example");
		fireEvent.click(screen.getByRole("button", { name: "Don't allow" }));
		await waitFor(() => {
			expect(assign).toHaveBeenCalledWith("https://evil.example/cb?error=access_denied");
		});
		expect(calls.find((call) => call.method === "POST")?.body).toEqual({ allow: false });
	});

	it("shows an ended request in the server's words and offers no buttons", async () => {
		window.history.replaceState({}, "", "/ui/authorize#gone");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/gone") {
				return answer(404, {
					message: "This authorization request is no longer valid",
					hint: "Start the sign-in again from the program.",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This authorization request is no longer valid (Start the sign-in again from the program.)",
		);
		expect(screen.queryByRole("button")).toBeNull();
		expect(window.location.hash).toBe("");
	});

	it("says a link with no request id has no authorization request", async () => {
		window.history.replaceState({}, "", "/ui/authorize");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This request has to be started again from the program.",
		);
		expect(screen.queryByRole("button")).toBeNull();
	});

	it("says a broken request id in the link is not an authorization request", async () => {
		window.history.replaceState({}, "", "/ui/authorize#%E0%A4%A");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This request has to be started again from the program.",
		);
	});

	it("keeps Allow disabled when the person belongs to no workspace", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-empty");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-empty") {
				return answer(
					200,
					request({
						workspaces: [],
						scopes: ["read"],
						refusal: "You are not a member of any workspace. Ask a hub admin to invite you to one.",
					}),
				);
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByText(/not a member of any workspace/)).toBeTruthy();
		expect(screen.getByText(/ask a hub admin to invite you/i)).toBeTruthy();
		expect(screen.queryByText(/mcp\.connect/)).toBeNull();
		expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
		expect(
			(screen.getByRole("button", { name: "Don't allow" }) as HTMLButtonElement).disabled,
		).toBe(false);
	});

	it("says in plain words when no workspace lets the person connect programs", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-no-connect");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-no-connect") {
				return answer(
					200,
					request({
						workspaces: [],
						refusal:
							"You do not have the mcp.connect permission in any workspace. Ask a workspace admin or owner to give it to you.",
					}),
				);
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByText(/mcp\.connect/)).toBeTruthy();
		expect(screen.getByText(/any workspace/)).toBeTruthy();
		expect(screen.getByText(/workspace admin or owner/)).toBeTruthy();
		expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
	});

	it("shows the named workspace as fixed text instead of a chooser", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-named");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-named") {
				return answer(200, request({ workspace: "acme", workspaces: ["acme"] }));
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		expect(screen.queryByLabelText("Workspace")).toBeNull();
		expect(screen.getByText("acme")).toBeTruthy();
	});

	it("says in plain words when browser sign-in is off on the hub", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-1");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByText(/Browser sign-in is turned off on this hub/)).toBeTruthy();
		expect(screen.queryByRole("button")).toBeNull();
	});

	it("shows a refusal from the server and keeps the buttons", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-refused");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-refused" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-refused" && call.method === "POST") {
				return answer(400, {
					message: "This program asked for another workspace",
					hint: "It can only be allowed for 'acme'.",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This program asked for another workspace (It can only be allowed for 'acme'.)",
		);
		expect(screen.getByRole("button", { name: "Allow" })).toBeTruthy();
	});

	it("clears the buttons when answering says the request is gone", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-gone-answer");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-gone-answer" && call.method === "GET") {
				return answer(200, request());
			}
			if (call.path === "/auth/oauth/requests/req-gone-answer" && call.method === "POST") {
				return answer(400, {
					code: "does_not_exist",
					message: "This authorization request is no longer valid",
					hint: "Start the sign-in again from the program.",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		await screen.findByRole("heading", { name: "Allow Test app to connect?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"This authorization request is no longer valid (Start the sign-in again from the program.)",
		);
		expect(screen.queryByRole("button")).toBeNull();
	});

	it("keeps Allow disabled while an admin has not approved the program and checks again", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-pending");
		fakeAssign();
		let approved = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-pending" && call.method === "GET") {
				return answer(200, request({ approved }));
			}
			if (call.path === "/auth/oauth/requests/req-pending" && call.method === "POST") {
				return answer(200, {
					redirect_to: "http://localhost:12345/callback?code=abc",
					expires_in: 600,
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByText(/waiting for a hub admin/i)).toBeTruthy();
		expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
		expect(
			(screen.getByRole("button", { name: "Don't allow" }) as HTMLButtonElement).disabled,
		).toBe(false);
		approved = true;
		fireEvent.click(screen.getByRole("button", { name: "Check again" }));
		await waitFor(() => {
			expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(
				false,
			);
		});
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await screen.findByRole("heading", { name: "Where is Test app running?" });
		const link = screen.getByRole("link", {
			name: "Continue to Test app",
		}) as HTMLAnchorElement;
		expect(link.href).toBe("http://localhost:12345/callback?code=abc");
	});

	it("keeps Allow disabled when the program asks for a workspace the person is not in", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-other-ws");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-other-ws") {
				return answer(
					200,
					request({
						workspace: "acme",
						workspaces: [],
						refusal: "You are not a member of workspace 'acme'.",
					}),
				);
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByText(/not a member of workspace 'acme'/i)).toBeTruthy();
		expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
		expect(
			(screen.getByRole("button", { name: "Don't allow" }) as HTMLButtonElement).disabled,
		).toBe(false);
	});

	it("says which permission is missing when a guest asks for a named workspace", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-guest-ws");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/requests/req-guest-ws") {
				return answer(
					200,
					request({
						workspace: "acme",
						workspaces: [],
						refusal:
							"You do not have the mcp.connect permission in workspace 'acme'. Ask a workspace admin or owner to give it to you.",
					}),
				);
			}
			return answer(200, EMPTY);
		});
		draw("/ui/authorize");
		expect(await screen.findByText(/mcp\.connect/)).toBeTruthy();
		expect(screen.getByText(/workspace admin or owner/)).toBeTruthy();
		expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
		expect(
			(screen.getByRole("button", { name: "Don't allow" }) as HTMLButtonElement).disabled,
		).toBe(false);
	});
});

describe("the device sign-in page", () => {
	const device = (overrides: Record<string, unknown> = {}) => ({
		client_name: "udl CLI",
		name: "laptop",
		scopes: ["read", "write"],
		workspaces: ["default", "acme"],
		...overrides,
	});

	it("asks for a code, shows the program and lets the person allow it", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/device" && call.method === "GET") {
				return answer(200, device());
			}
			if (call.path === "/auth/oauth/device" && call.method === "POST") {
				return answer(200, { status: "approved" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");

		expect(await screen.findByRole("heading", { name: "Connect a program" })).toBeTruthy();
		fireEvent.change(screen.getByLabelText("Code"), { target: { value: " ABCD-1234 " } });
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));

		expect(await screen.findByRole("heading", { name: "Allow laptop to sign in?" })).toBeTruthy();
		expect(screen.getByText(/udl CLI wants to connect/)).toBeTruthy();
		expect(screen.getByText(/under personal tokens/)).toBeTruthy();
		const workspace = screen.getByLabelText("Workspace") as HTMLSelectElement;
		expect(workspace.value).toBe("default");
		fireEvent.change(workspace, { target: { value: "acme" } });
		expect(
			(screen.getByRole("radio", { name: "Read and change" }) as HTMLInputElement).checked,
		).toBe(true);
		fireEvent.click(screen.getByRole("radio", { name: "Read" }));
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));

		expect(await screen.findByText("Approved. You can return to the program.")).toBeTruthy();
		expect(screen.queryByRole("button")).toBeNull();
		const posted = calls.find(
			(call) => call.path === "/auth/oauth/device" && call.method === "POST",
		);
		expect(posted?.body).toEqual({
			user_code: "ABCD-1234",
			allow: true,
			workspace: "acme",
			scopes: ["read"],
		});
	});

	it("shows no alert when a device allow confirmation is cancelled", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/device" && call.method === "GET") {
				return answer(200, device());
			}
			if (call.path === "/auth/oauth/device" && call.method === "POST") {
				return answer(403, { code: "confirmation_required", message: "Confirm it's you first" });
			}
			if (call.path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: true, passkeys: [], passkey: null });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");
		fireEvent.change(await screen.findByLabelText("Code"), { target: { value: "CODE-1" } });
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		await screen.findByRole("heading", { name: "Allow laptop to sign in?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(1));
		answerConfirmation(false);
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(0));
		await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
	});

	it("shows an empty code field and asks nothing when opened with #CODE", async () => {
		window.history.replaceState({}, "", "/ui/device#CODE-99");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/device" && call.method === "GET") {
				return answer(200, device({ name: "desktop" }));
			}
			if (call.path === "/auth/oauth/device" && call.method === "POST") {
				return answer(200, { status: "denied" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");

		expect(await screen.findByRole("heading", { name: "Connect a program" })).toBeTruthy();
		expect((screen.getByLabelText("Code") as HTMLInputElement).value).toBe("");
		expect(window.location.hash).toBe("");
		expect(calls.filter((call) => call.path === "/auth/oauth/device")).toHaveLength(0);

		fireEvent.change(screen.getByLabelText("Code"), { target: { value: "CODE-99" } });
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		expect(await screen.findByRole("heading", { name: "Allow desktop to sign in?" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Don't allow" }));
		expect(await screen.findByText("Denied. The program was not allowed in.")).toBeTruthy();
		expect(screen.queryByRole("button")).toBeNull();
		const posted = calls.find(
			(call) => call.path === "/auth/oauth/device" && call.method === "POST",
		);
		expect(posted?.body).toEqual({ user_code: "CODE-99", allow: false });
	});

	it("shows the server's words above the code field and keeps what was typed", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/device" && call.method === "GET") {
				return answer(404, {
					message: "This device code is not valid or has expired",
					hint: "Run `udl login` again for a new code.",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");
		fireEvent.change(await screen.findByLabelText("Code"), { target: { value: "BAD" } });
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		const alert = await screen.findByRole("alert");
		const field = screen.getByLabelText("Code") as HTMLInputElement;
		expect(alert).toHaveProperty(
			"textContent",
			"This device code is not valid or has expired (Run `udl login` again for a new code.)",
		);
		expect(field.value).toBe("BAD");
		expect(alert.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Allow" })).toBeNull();
		expect(screen.queryByRole("button", { name: "Don't allow" })).toBeNull();
	});

	it("keeps Allow disabled when the account has no workspace", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/device" && call.method === "GET") {
				return answer(200, device({ workspaces: [] }));
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");
		fireEvent.change(await screen.findByLabelText("Code"), { target: { value: "CODE" } });
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		expect(await screen.findByText(/no workspace/)).toBeTruthy();
		expect((screen.getByRole("button", { name: "Allow" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
	});

	it("shows a refusal when answering fails and keeps the buttons", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/device" && call.method === "GET") {
				return answer(200, device());
			}
			if (call.path === "/auth/oauth/device" && call.method === "POST") {
				return answer(400, {
					message: "You are not a member of workspace 'other'",
					hint: "Ask a hub admin to add you to it.",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");
		fireEvent.change(await screen.findByLabelText("Code"), { target: { value: "CODE" } });
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		await screen.findByRole("heading", { name: "Allow laptop to sign in?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"You are not a member of workspace 'other' (Ask a hub admin to add you to it.)",
		);
		expect(screen.getByRole("button", { name: "Allow" })).toBeTruthy();
	});

	it("returns to an empty code field when answering says the code is gone", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/oauth/device" && call.method === "GET") {
				return answer(200, device());
			}
			if (call.path === "/auth/oauth/device" && call.method === "POST") {
				return answer(400, {
					code: "does_not_exist",
					message: "This device code is not valid or has expired",
					hint: "Run `udl login` again for a new code.",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");
		fireEvent.change(await screen.findByLabelText("Code"), { target: { value: "CODE" } });
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		await screen.findByRole("heading", { name: "Allow laptop to sign in?" });
		fireEvent.click(screen.getByRole("button", { name: "Allow" }));
		const alert = await screen.findByRole("alert");
		const field = screen.getByLabelText("Code") as HTMLInputElement;
		expect(alert).toHaveProperty(
			"textContent",
			"This device code is not valid or has expired (Run `udl login` again for a new code.)",
		);
		expect(field.value).toBe("");
		expect(alert.compareDocumentPosition(field) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Allow" })).toBeNull();
		expect(screen.queryByRole("button", { name: "Don't allow" })).toBeNull();
	});

	it("ignores a broken fragment and asks nothing", async () => {
		window.history.replaceState({}, "", "/ui/device#%E0%A4%A");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");
		expect(await screen.findByRole("heading", { name: "Connect a program" })).toBeTruthy();
		expect((screen.getByLabelText("Code") as HTMLInputElement).value).toBe("");
		expect(window.location.hash).toBe("");
		expect(calls.filter((call) => call.path === "/auth/oauth/device")).toHaveLength(0);
	});
});

describe("connected programs on the account page", () => {
	it("lists each grant and disconnects one after asking", async () => {
		let grants = [
			{
				id: "g1",
				client_name: "Claude",
				workspace: "default",
				scopes: ["read", "write"],
				created_at: "2026-01-01T00:00:00Z",
				last_used_at: null,
			},
		];
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants" && call.method === "GET") {
				return answer(200, { grants });
			}
			if (call.path === "/auth/account/oauth/grants/g1" && call.method === "DELETE") {
				grants = [];
				return answer(200, { revoked: true });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");

		expect(await screen.findByText("Claude")).toBeTruthy();
		expect(screen.getByText("default · Read and change data")).toBeTruthy();
		expect(screen.getByText(/last used never/)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
		const dialog = await screen.findByRole("dialog");
		expect(dialog.textContent).toContain('Disconnect the program "Claude"');
		fireEvent.click(within(dialog).getByRole("button", { name: "Disconnect" }));
		expect(await screen.findByText("Program disconnected.")).toBeTruthy();
		expect(await screen.findByText("No connected programs yet.")).toBeTruthy();
		expect(
			calls.some(
				(call) => call.method === "DELETE" && call.path === "/auth/account/oauth/grants/g1",
			),
		).toBe(true);
	});

	it("keeps the account when the connected programs cannot be read", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants" && call.method === "GET") {
				return answer(500, { message: "The programs database is away" });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");

		expect(await screen.findByText("Alice")).toBeTruthy();
		expect(screen.getByRole("heading", { name: "Sessions" })).toBeTruthy();
		expect(screen.getByRole("heading", { name: "Personal tokens" })).toBeTruthy();
		const section = screen.getByRole("heading", { name: "Connected programs" }).closest("section");
		expect(section).not.toBeNull();
		const alert = await within(section as HTMLElement).findByRole("alert");
		expect(alert.textContent).toContain("The programs database is away");
		expect(within(section as HTMLElement).queryByText("No connected programs yet.")).toBeNull();
	});

	it("hides connected programs when browser sign-in is off", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({
			available: true,
			oauthAvailable: false,
			viewer: "person",
			hubAdmin: false,
		});
		draw("/ui/account");

		expect(await screen.findByText("Alice")).toBeTruthy();
		expect(screen.queryByRole("heading", { name: "Connected programs" })).toBeNull();
		expect(calls.some((call) => call.path === "/auth/account/oauth/grants")).toBe(false);
	});

	it("shows the AI setup prompt, copies it, and shows each program's steps", async () => {
		const writeText = vi.fn(async (_text: string) => undefined);
		Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");

		expect(await screen.findByRole("heading", { name: "Set up with your AI" })).toBeTruthy();
		const prompt = screen.getByRole("region", { name: "AI setup prompt" });
		expect(prompt.textContent).toContain("https://hub.example/w/default/mcp");
		expect(prompt.textContent).toContain("`get_me`");
		expect(prompt.textContent).toContain("claude mcp add --transport http udl");
		expect(screen.getByText(/appears under Connected programs here/)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
		expect(writeText).toHaveBeenCalledWith(account().ai_setup.text);
		expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();

		const program = screen.getByLabelText("Your program") as HTMLSelectElement;
		const steps = screen.getByLabelText("Claude Code steps");
		expect(within(steps).getByText("claude mcp login udl")).toBeTruthy();
		expect(within(steps).getByText("Sign in when Claude Code asks.")).toBeTruthy();
		fireEvent.click(within(steps).getByRole("button", { name: "Copy Claude Code step 2" }));
		expect(writeText).toHaveBeenCalledWith("claude mcp login udl");
		expect(
			await within(steps).findByRole("button", { name: "Copy Claude Code step 2" }),
		).toBeTruthy();

		fireEvent.change(program, { target: { value: "codex" } });
		const codex = screen.getByLabelText("Codex steps");
		expect(
			within(codex).getByText("codex mcp add udl --url https://hub.example/w/default/mcp"),
		).toBeTruthy();
		expect(within(codex).getByText("Sign in through the browser when Codex asks.")).toBeTruthy();
		fireEvent.click(within(codex).getByRole("button", { name: "Copy Codex step 1" }));
		expect(writeText).toHaveBeenCalledWith(
			"codex mcp add udl --url https://hub.example/w/default/mcp",
		);
	});

	it("names the step that could not be copied, not the prompt", async () => {
		Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");

		expect(await screen.findByRole("heading", { name: "Set up with your AI" })).toBeTruthy();
		const steps = screen.getByLabelText("Claude Code steps");
		fireEvent.click(within(steps).getByRole("button", { name: "Copy Claude Code step 2" }));
		expect(within(steps).getByRole("alert").textContent).toContain(
			"Could not copy step 2. Select the command and copy it by hand.",
		);
		expect(within(steps).queryByText(/Select the prompt/)).toBeNull();
		expect(within(steps).getByRole("button", { name: "Copy Claude Code step 2" }).textContent).toBe(
			"Copy",
		);
		fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
		expect(screen.getByText("Could not copy. Select the prompt and copy it by hand.")).toBeTruthy();
	});

	it("shows one sentence and no steps when setup is not available", async () => {
		const unavailable = account();
		const noAddress = {
			...unavailable,
			ai_setup: {
				...unavailable.ai_setup,
				available: false,
				text: "This hub has no public address yet, so programs cannot connect until a hub admin sets [hub] public_url (see docs/hub.md).",
				address: "",
				programs: [],
			},
		};
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, noAddress);
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");

		expect(await screen.findByText(/This hub has no public address yet/)).toBeTruthy();
		expect(screen.queryByRole("region", { name: "AI setup prompt" })).toBeNull();
		expect(screen.queryByRole("button", { name: "Copy prompt" })).toBeNull();
		expect(screen.queryByLabelText("Your program")).toBeNull();
	});

	it("polls for a new connection only after Copy, every 5 s for 10 min, and on focus", async () => {
		vi.useFakeTimers({ shouldAdvanceTime: true });
		try {
			let grants: Array<Record<string, unknown>> = [];
			const calls = serve((call) => {
				if (call.path === "/auth/methods") {
					return answer(200, { people: true, oauth: true });
				}
				if (call.path === "/auth/account" && call.method === "GET") {
					return answer(200, account());
				}
				if (call.path === "/auth/account/oauth/grants" && call.method === "GET") {
					return answer(200, { grants });
				}
				return answer(200, EMPTY);
			});
			usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
			draw("/ui/account");
			expect(await screen.findByText("No connected programs yet.")).toBeTruthy();
			const grantCalls = () =>
				calls.filter((call) => call.path === "/auth/account/oauth/grants").length;
			const initial = grantCalls();
			await vi.advanceTimersByTimeAsync(12_000);
			expect(grantCalls()).toBe(initial);

			fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
			await vi.advanceTimersByTimeAsync(5_000);
			expect(grantCalls()).toBe(initial + 1);
			grants = [
				{
					id: "g2",
					client_name: "Claude Code",
					workspace: "default",
					scopes: ["read", "write"],
					created_at: "2026-01-01T00:00:00Z",
					last_used_at: null,
				},
			];
			await vi.advanceTimersByTimeAsync(5_000);
			expect(await screen.findByText("Claude Code is connected.")).toBeTruthy();
			const afterPoll = grantCalls();
			fireEvent(window, new Event("focus"));
			expect(grantCalls()).toBe(afterPoll + 1);

			await vi.advanceTimersByTimeAsync(10 * 60 * 1_000);
			const afterLimit = grantCalls();
			await vi.advanceTimersByTimeAsync(15_000);
			expect(grantCalls()).toBe(afterLimit);
			fireEvent(window, new Event("focus"));
			expect(grantCalls()).toBe(afterLimit);
		} finally {
			vi.useRealTimers();
		}
	});

	it("does not announce connections that were there before the grants loaded", async () => {
		const writeText = vi.fn(async (_text: string) => undefined);
		Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
		const gate: { release?: () => void } = {};
		let grantCalls = 0;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants") {
				grantCalls += 1;
				if (grantCalls === 1) {
					return new Promise<Response>((resolve) => {
						gate.release = () =>
							resolve(
								answer(200, {
									grants: [
										{
											id: "old",
											client_name: "Old program",
											workspace: "default",
											scopes: ["read"],
											created_at: "2026-01-01T00:00:00Z",
											last_used_at: null,
										},
									],
								}),
							);
					});
				}
				return answer(200, {
					grants: [
						{
							id: "old",
							client_name: "Old program",
							workspace: "default",
							scopes: ["read"],
							created_at: "2026-01-01T00:00:00Z",
							last_used_at: null,
						},
					],
				});
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByRole("button", { name: "Copy prompt" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
		expect(gate.release).toBeDefined();
		gate.release?.();
		await vi.waitFor(() => expect(screen.queryByText("Old program is connected.")).toBeNull());
	});

	it("copying a single step also starts looking for a new connection", async () => {
		vi.useFakeTimers({ shouldAdvanceTime: true });
		try {
			const writeText = vi.fn(async (_text: string) => undefined);
			Object.defineProperty(navigator, "clipboard", { value: { writeText }, configurable: true });
			const calls = serve((call) => {
				if (call.path === "/auth/methods") {
					return answer(200, { people: true, oauth: true });
				}
				if (call.path === "/auth/account" && call.method === "GET") {
					return answer(200, account());
				}
				if (call.path === "/auth/account/oauth/grants" && call.method === "GET") {
					return answer(200, { grants: [] });
				}
				return answer(200, EMPTY);
			});
			usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
			draw("/ui/account");
			expect(await screen.findByRole("button", { name: "Copy Claude Code step 2" })).toBeTruthy();
			const grantCalls = () =>
				calls.filter((call) => call.path === "/auth/account/oauth/grants").length;
			const initial = grantCalls();
			fireEvent.click(screen.getByRole("button", { name: "Copy Claude Code step 2" }));
			await vi.advanceTimersByTimeAsync(5_000);
			expect(grantCalls()).toBe(initial + 1);
		} finally {
			vi.useRealTimers();
		}
	});

	it("says so when copying fails without clipboard rights", async () => {
		Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/account/oauth/grants") {
				return answer(200, { grants: [] });
			}
			return answer(200, EMPTY);
		});
		usePeople.setState({ available: true, viewer: "person", hubAdmin: false });
		draw("/ui/account");
		expect(await screen.findByRole("button", { name: "Copy prompt" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Copy prompt" }));
		expect(
			await screen.findByText(/Could not copy. Select the prompt and copy it by hand./),
		).toBeTruthy();
	});
});

describe("returning to a next page after signing in", () => {
	it("accepts only paths inside /ui/ on this origin", () => {
		expect(safeNext("/ui/device#CODE")).toBe("/ui/device");
		expect(safeNext("/ui/authorize#req")).toBe("/ui/authorize");
		expect(safeNext("/ui/device?x=1#CODE")).toBe("/ui/device?x=1");
		expect(safeNext(undefined)).toBeNull();
		expect(safeNext("https://evil.example/ui/x")).toBeNull();
		expect(safeNext("//evil.example/ui/x")).toBeNull();
		expect(safeNext("/other")).toBeNull();
		expect(safeNext("/uix/authorize")).toBeNull();
		expect(safeNext("http://[")).toBeNull();
	});

	it("keeps a next page inside the current workspace's address", () => {
		expect(nextPath(undefined)).toBeNull();
		expect(nextPath("/ui/device")).toBe("/device");
		window.history.replaceState({}, "", "/ui/w/acme/account");
		expect(nextPath("/ui/w/acme/tasks")).toBe("/tasks");
		expect(nextPath("/ui/w/acme")).toBe("/");
		expect(nextPath("/ui/tasks")).toBe("/tasks");
	});

	it("sends a signed-out visitor of the authorize page to login with the next address", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-9");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/sites") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(401, { message: "no" });
		});
		const router = draw("/ui/authorize#req-9");
		expect(await screen.findByLabelText("Handle or email")).toBeTruthy();
		await waitFor(() => {
			expect(router.state.location.pathname).toBe("/login");
		});
		expect(router.state.location.search).toEqual({ next: "/ui/authorize" });
	});

	it("keeps the authorization request across signing in and does not put its id in the login address", async () => {
		window.history.replaceState({}, "", "/ui/authorize#req-mem");
		let signedIn = false;
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return signedIn ? answer(200, account()) : answer(401, { message: "Sign in required" });
			}
			if (call.path === "/auth/oauth/requests/req-mem" && call.method === "GET") {
				return answer(200, {
					client_name: "Test app",
					redirect_host: "localhost:12345",
					local: true,
					workspaces: ["default"],
					scopes: ["read", "write"],
					approved: true,
					workspace: null,
				});
			}
			if (call.path === "/session/workspaces") {
				return signedIn
					? answer(200, { workspaces: ["default"] })
					: answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		const router = draw("/ui/authorize");
		expect(await screen.findByLabelText("Handle or email")).toBeTruthy();
		await waitFor(() => {
			expect(router.state.location.pathname).toBe("/login");
		});
		expect(router.state.location.search).toEqual({ next: "/ui/authorize" });
		expect(JSON.stringify(router.state.location.search)).not.toContain("req-mem");

		fireEvent.change(screen.getByLabelText("Handle or email"), { target: { value: "alice" } });
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));
		expect(await screen.findByRole("heading", { name: "Allow Test app to connect?" })).toBeTruthy();
		await waitFor(() => {
			expect(router.state.location.pathname).toBe("/authorize");
		});
		expect(
			calls.some((call) => call.path === "/auth/oauth/requests/req-mem" && call.method === "GET"),
		).toBe(true);
	});

	it("goes to the next page after a password sign-in", async () => {
		const assign = fakeAssign();
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/sign-in") {
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/session/preferences" && call.method === "GET") {
				return answer(200, { start_page: { to: "/events" } });
			}
			if (call.path === "/session/workspaces") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		const router = draw("/ui/login?next=%2Fui%2Faccount");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		await waitFor(() => {
			expect(router.state.location.pathname).toBe("/account");
		});
		expect(assign).not.toHaveBeenCalled();
	});

	it("goes to a next page without asking for plugins, pages or preferences first", async () => {
		const calls = serve(() => answer(200, EMPTY));

		await expect(landing("/account")).resolves.toBe("/account");

		expect(calls).toEqual([]);
	});

	it("ignores a next page outside the shell and lands where the person may read", async () => {
		const assign = fakeAssign();
		let signedIn = false;
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/sign-in") {
				signedIn = true;
				return answer(200, { user: "alice" });
			}
			if (call.path === "/auth/account") {
				return answer(200, account());
			}
			if (call.path === "/session/workspaces") {
				return signedIn ? answer(200, EMPTY) : answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/login?next=https%3A%2F%2Fevil.example%2Fui%2Fx");
		fireEvent.change(await screen.findByLabelText("Handle or email"), {
			target: { value: "alice" },
		});
		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "correct horse" } });
		fireEvent.change(screen.getByLabelText("Code or recovery code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
		expect(assign).not.toHaveBeenCalled();
	});

	it("says in plain words when browser sign-in is off on the hub", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: false });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		draw("/ui/device");
		expect(await screen.findByText(/Browser sign-in is turned off on this hub/)).toBeTruthy();
		expect(screen.queryByLabelText("Code")).toBeNull();
	});
});

describe("OAuth scope words", () => {
	it("names each scope and the whole set in words", () => {
		expect(scopeLabel("read")).toBe("Read");
		expect(scopeLabel("write")).toBe("Read and change");
		expect(scopeLabel("admin")).toBe("admin");
		expect(scopesInWords(["read", "write"])).toBe("Read and change data");
		expect(scopesInWords(["read"])).toBe("Read data");
		expect(scopesInWords(["write"])).toBe("Read and change data");
		expect(scopesInWords([])).toBe("No access");
		expect(scopesInWords(["admin"])).toBe("admin");
	});
});

describe("signing in with another device", () => {
	it("signs in from the login page, showing the code and QR and landing on the dashboard", async () => {
		vi.useFakeTimers({ shouldAdvanceTime: true });
		try {
			let signedIn = false;
			let polls = 0;
			const calls = serve((call) => {
				if (call.path === "/auth/methods") {
					return answer(200, { people: true, oauth: true });
				}
				if (call.path === "/auth/device/start") {
					return answer(200, {
						link: "link-123",
						code: "ABCD-EFGH",
						number: "42",
						expires_at: "2099-01-01T00:05:00Z",
						url: "https://hub.example/ui/another-device#link-123",
					});
				}
				if (call.path === "/auth/device/status") {
					polls += 1;
					if (polls < 3) {
						return answer(200, { state: "pending" });
					}
					signedIn = true;
					return answer(200, { state: "signed_in", user: "alice" });
				}
				if (call.path === "/auth/account") {
					return answer(200, account());
				}
				if (call.path === "/sites" && !signedIn) {
					return answer(401, { message: "Sign in required" });
				}
				return answer(200, EMPTY);
			});
			draw("/ui/login");
			fireEvent.click(await screen.findByRole("button", { name: "Sign in with another device" }));
			expect(await screen.findByText("ABCD-EFGH")).toBeTruthy();
			expect(screen.getByText("Or type this code there")).toBeTruthy();
			expect(screen.getByText("Choose this number on the other device")).toBeTruthy();
			expect(screen.getByText("42")).toBeTruthy();
			expect(
				screen.getByRole("img", { name: "QR code to sign in with another device" }),
			).toBeTruthy();
			expect(screen.getByText(/Waiting for approval/)).toBeTruthy();

			await vi.advanceTimersByTimeAsync(2_000);
			expect(session.getState().state).toBe("signed-out");
			await vi.advanceTimersByTimeAsync(2_000);
			expect(await screen.findByRole("heading", { level: 1, name: "Dashboard" })).toBeTruthy();
			expect(session.getState().state).toBe("signed-in");
			const statusCalls = calls.filter((call) => call.path === "/auth/device/status");
			expect(statusCalls.length).toBe(3);
			expect(statusCalls[0]?.body).toEqual({});
		} finally {
			vi.useRealTimers();
		}
	});

	it("shows the server's words when a device sign-in stops, and can start again or cancel", async () => {
		vi.useFakeTimers({ shouldAdvanceTime: true });
		try {
			let starts = 0;
			let polls = 0;
			serve((call) => {
				if (call.path === "/auth/methods") {
					return answer(200, { people: true, oauth: true });
				}
				if (call.path === "/auth/device/start") {
					starts += 1;
					return answer(200, {
						link: `link-${starts}`,
						code: starts === 1 ? "AAAA-AAAA" : "BBBB-BBBB",
						number: "42",
						expires_at: "2099-01-01T00:05:00Z",
						url: `https://hub.example/ui/another-device#link-${starts}`,
					});
				}
				if (call.path === "/auth/device/status") {
					polls += 1;
					if (polls === 1) {
						return answer(404, {
							message: "This sign-in request is not valid or has expired",
							hint: "Start again on the device that wants to sign in.",
						});
					}
					return answer(200, { state: "pending" });
				}
				if (call.path === "/sites") {
					return answer(401, { message: "Sign in required" });
				}
				return answer(200, EMPTY);
			});
			draw("/ui/login");
			fireEvent.click(await screen.findByRole("button", { name: "Sign in with another device" }));
			expect(await screen.findByRole("alert")).toHaveProperty(
				"textContent",
				expect.stringContaining("This sign-in request is not valid or has expired"),
			);
			fireEvent.click(screen.getByRole("button", { name: "Try again" }));
			expect(await screen.findByText("BBBB-BBBB")).toBeTruthy();
			fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
			expect(await screen.findByLabelText("Handle or email")).toBeTruthy();
		} finally {
			vi.useRealTimers();
		}
	});

	it("asks which number the other device shows when opened from the link, then approves", async () => {
		window.history.replaceState({}, "", "/ui/another-device#link-abc");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/device/inspect") {
				return answer(200, {
					browser: "Firefox on Linux",
					address: "203.0.113.9",
					asked_at: "2026-01-01T00:00:00Z",
					expires_at: "2026-01-01T00:05:00Z",
					numbers: ["17", "42", "83"],
				});
			}
			if (call.path === "/auth/device/approve") {
				return answer(200, {
					approved: true,
					browser: "Firefox on Linux",
					address: "203.0.113.9",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/another-device#link-abc");
		expect(await screen.findByText("Firefox on Linux")).toBeTruthy();
		expect(screen.getByText("203.0.113.9")).toBeTruthy();
		expect(
			screen.getByText(
				"Go on only if you are signing in yourself right now. udl never sends you such a link.",
			),
		).toBeTruthy();
		expect(screen.getByText("Which number does the other device show?")).toBeTruthy();
		expect(screen.getByRole("button", { name: "It isn't me" })).toBeTruthy();
		expect(window.location.hash).toBe("");
		const kept = [
			...Array.from({ length: localStorage.length }, (_, at) =>
				localStorage.getItem(localStorage.key(at) ?? ""),
			),
			...Array.from({ length: sessionStorage.length }, (_, at) =>
				sessionStorage.getItem(sessionStorage.key(at) ?? ""),
			),
		];
		expect(kept.some((value) => (value ?? "").includes("link-abc"))).toBe(false);
		fireEvent.click(screen.getByRole("button", { name: "42" }));
		expect(await screen.findByText("Firefox on Linux is now signed in.")).toBeTruthy();
		const inspected = calls.find((call) => call.path === "/auth/device/inspect");
		expect(inspected?.body).toEqual({ link: "link-abc" });
		const approved = calls.find((call) => call.path === "/auth/device/approve");
		expect(approved?.body).toEqual({ link: "link-abc", number: "42", allow: true });
	});

	it("asks for the code when the page was not opened by scanning, and can refuse", async () => {
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/device/inspect") {
				const body = call.body as { code?: string };
				if (body.code === "WRONG-CODE") {
					return answer(401, {
						message: "That code is not right",
						hint: "Check the code shown on the other device and try again.",
					});
				}
				return answer(200, {
					browser: "Safari on iPhone",
					address: "198.51.100.7",
					asked_at: "2026-01-01T00:00:00Z",
					expires_at: "2026-01-01T00:05:00Z",
					numbers: null,
				});
			}
			if (call.path === "/auth/device/approve") {
				return answer(200, { approved: false });
			}
			return answer(200, EMPTY);
		});
		draw("/ui/another-device");
		fireEvent.change(await screen.findByLabelText("Code shown on the other device"), {
			target: { value: "WRONG-CODE" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("That code is not right"),
		);
		fireEvent.change(screen.getByLabelText("Code shown on the other device"), {
			target: { value: "ABCD-EFGH" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Continue" }));
		expect(await screen.findByText("Safari on iPhone")).toBeTruthy();
		expect(screen.getByText(/Nobody from udl asks you for a code\./)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "It isn't me" }));
		expect(await screen.findByText(/was refused/)).toBeTruthy();
		const approved = calls.find((call) => call.path === "/auth/device/approve");
		expect(approved?.body).toEqual({ code: "ABCD-EFGH", allow: false });
	});

	it("shows the sentence when the other device refused the sign-in and stops polling", async () => {
		vi.useFakeTimers({ shouldAdvanceTime: true });
		try {
			let polls = 0;
			serve((call) => {
				if (call.path === "/auth/methods") {
					return answer(200, { people: true, oauth: true });
				}
				if (call.path === "/auth/device/start") {
					return answer(200, {
						link: "link-1",
						code: "AAAA-AAAA",
						number: "42",
						expires_at: "2099-01-01T00:05:00Z",
						url: "https://hub.example/ui/another-device#link-1",
					});
				}
				if (call.path === "/auth/device/status") {
					polls += 1;
					return answer(200, {
						state: "refused",
						message: "The sign-in was refused on the other device.",
					});
				}
				if (call.path === "/sites") {
					return answer(401, { message: "Sign in required" });
				}
				return answer(200, EMPTY);
			});
			draw("/ui/login");
			fireEvent.click(await screen.findByRole("button", { name: "Sign in with another device" }));
			expect(await screen.findByRole("alert")).toHaveProperty(
				"textContent",
				expect.stringContaining("The sign-in was refused on the other device."),
			);
			expect(screen.queryByText("AAAA-AAAA")).toBeNull();
			await vi.advanceTimersByTimeAsync(4_000);
			expect(polls).toBe(1);
		} finally {
			vi.useRealTimers();
		}
	});

	it("shows an error and returns to the code form when the number is wrong", async () => {
		window.history.replaceState({}, "", "/ui/another-device#link-abc");
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			if (call.path === "/auth/device/inspect") {
				return answer(200, {
					browser: "Firefox on Linux",
					address: "203.0.113.9",
					asked_at: "2026-01-01T00:00:00Z",
					expires_at: "2026-01-01T00:05:00Z",
					numbers: ["17", "42", "83"],
				});
			}
			if (call.path === "/auth/device/approve") {
				return answer(401, {
					message: "That number is not the one shown on the other device",
					hint: "The sign-in request has ended; start again on that device.",
				});
			}
			return answer(200, EMPTY);
		});
		draw("/ui/another-device#link-abc");
		fireEvent.click(await screen.findByRole("button", { name: "17" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("That number is not the one shown on the other device"),
		);
		expect(await screen.findByLabelText("Code shown on the other device")).toBeTruthy();
	});

	it("marks a session signed in with another device on the account page", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(
					200,
					account({
						sessions: [
							{
								id: "s1",
								ip: "127.0.0.1",
								user_agent: "Firefox on Linux",
								created_at: "2026-01-01T00:00:00Z",
								last_seen_at: "2026-01-01T01:00:00Z",
								expires_at: "2026-01-01T12:00:00Z",
								current: true,
								signed_in_with: "another_device",
							},
						],
					}),
				);
			}
			return answer(200, EMPTY);
		});
		draw("/ui/account");
		expect(await screen.findByText("signed in with another device")).toBeTruthy();
	});

	it("asks a signed-out visitor to sign in first and approves nothing", async () => {
		window.history.replaceState({}, "", "/ui/another-device#tok-abc");
		const calls = serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/session/workspaces") {
				return answer(401, { message: "Sign in required" });
			}
			return answer(200, EMPTY);
		});
		const router = draw("/ui/another-device#tok-abc");
		expect(await screen.findByText(/Sign in to udl on this device first/)).toBeTruthy();
		expect(screen.getByText(/type the code here or scan the link again/)).toBeTruthy();
		expect(window.location.hash).toBe("");
		const kept = [
			...Array.from({ length: localStorage.length }, (_, at) =>
				localStorage.getItem(localStorage.key(at) ?? ""),
			),
			...Array.from({ length: sessionStorage.length }, (_, at) =>
				sessionStorage.getItem(sessionStorage.key(at) ?? ""),
			),
		];
		expect(kept.some((value) => (value ?? "").includes("tok-abc"))).toBe(false);
		expect(calls.filter((call) => call.path.startsWith("/auth/device")).length).toBe(0);
		fireEvent.click(screen.getByRole("link", { name: "Sign in" }));
		await waitFor(() => expect(router.state.location.pathname).toBe("/login"));
		expect(router.state.location.search).toEqual({ next: "/ui/another-device" });
	});

	it("offers signing in another device from the account page", async () => {
		serve((call) => {
			if (call.path === "/auth/methods") {
				return answer(200, { people: true, oauth: true });
			}
			if (call.path === "/auth/account" && call.method === "GET") {
				return answer(200, account());
			}
			return answer(200, EMPTY);
		});
		draw("/ui/account");
		expect(await screen.findByRole("heading", { level: 1, name: "Account" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Sign in another device" }));
		expect(await screen.findByLabelText("Code shown on the other device")).toBeTruthy();
	});
});
