/**
 * -------------------
 * - Accounts.test.tsx -
 * -------------------
 *
 * An integration's accounts: what udl lists, checking one (and what a failed check says),
 * disconnecting one only when asked, and connecting one — with tokens, with options, by OAuth,
 * and the ways an integration offers when it offers more than one.
 */

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { components } from "@udl/api";
import { FakeUdl } from "@udl/api/testing";
import { act } from "react";
import { beforeEach, describe, expect, it } from "vitest";
import { ConfirmHost } from "../components/ConfirmHost";
import { publishChange } from "../plugins/changes";
import { confirms } from "../stores/confirms";
import { AccountsTab } from "./Accounts";
import type { GeneratedPlugin } from "./spec";

/** An account, as the API's schema holds one. */
type Account = components["schemas"]["AccountInfo"];

/** What connecting one answers. */
type ConnectAnswer = components["schemas"]["Connection"];

function plugin(overrides: Partial<GeneratedPlugin> = {}): GeneratedPlugin {
	return {
		name: "gmail",
		kind: "udl.integrations",
		title: "Gmail",
		summary: "",
		has_ui_plugin: false,
		operations: [],
		settings: null,
		accounts: { connect: ["tokens"], access_levels: ["read"], options_schema: {} },
		event_types: [],
		...overrides,
	};
}

/** The GitHub account options, as the schema says how each field is shown and for which way. */
function githubOptionsSchema() {
	return {
		type: "object",
		properties: {
			repos: { type: "array", "x-udl-ui": { label: "Repositories", methods: ["tokens"] } },
			app_owner: { type: "string", "x-udl-ui": { label: "For whom", methods: ["app"] } },
			app_name: { type: "string", "x-udl-ui": { label: "App name", methods: ["app"] } },
			app_workflows: {
				type: "boolean",
				default: true,
				"x-udl-ui": { label: "May change workflow files", methods: ["app"] },
			},
			app_id: { type: "integer", "x-udl-ui": { filled: true } },
			app_slug: { type: "string", "x-udl-ui": { filled: true } },
			client_id: { type: "string", "x-udl-ui": { filled: true } },
			oauth_only: { type: "string", "x-udl-ui": { label: "OAuth only", methods: ["oauth"] } },
		},
	};
}

/** An account as udl lists one (its `id` is udl's own, its `account` the ref the API takes). */
function account(integration: string, name: string, overrides: Partial<Account> = {}): Account {
	return {
		id: `3f1b6c62-0000-4000-8000-${name.padEnd(12, "0").slice(0, 12)}`,
		account: `${integration}:${name}`,
		integration,
		name,
		method: "tokens",
		status: "connected",
		enabled: true,
		access: ["read"],
		options: {},
		pending_until: null,
		last_error: null,
		created_at: "2026-01-01T00:00:00Z",
		connected_at: "2026-01-01T00:00:00Z",
		identity: { id: "1", display: name },
		...overrides,
	};
}

function draw(one = plugin(), fake = new FakeUdl()) {
	render(
		<>
			<AccountsTab plugin={one} api={fake.api()} />
			<ConfirmHost />
		</>,
	);
	return fake;
}

beforeEach(() => {
	// (A question left open by a test is not the next test's.)
	confirms.setState({ asked: [] });
});

describe("an integration's accounts", () => {
	it("lists only its own accounts", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({
			accounts: [account("gmail", "work"), account("slack", "team")],
		}));

		expect(await screen.findByText("gmail:work")).toBeDefined();
		expect(screen.queryByText("slack:team")).toBeNull();
	});

	it("says it has none yet", async () => {
		draw().handle("list_accounts", () => ({ accounts: [] }));

		expect(await screen.findByText("No accounts yet.")).toBeDefined();
	});

	it("says what udl said when it could not list them", async () => {
		draw().handle("list_accounts", () => {
			throw new Error("the store is locked");
		});

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("the store is locked"),
		);
	});

	it("clears a read's error on the next good read", async () => {
		let broken = true;
		const fake = draw();
		fake.handle("list_accounts", () => {
			if (broken) throw new Error("the store is locked");
			return { accounts: [] };
		});
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("the store is locked"),
		);
		broken = false;
		act(() => {
			publishChange({ workspace: "default", kind: "account", resource: "account:gmail:work" });
		});
		await waitFor(() => expect(screen.queryByText(/the store is locked/)).toBeNull());
		expect(await screen.findByText("No accounts yet.")).toBeTruthy();
	});

	it("keeps what a check said when the accounts are read again", async () => {
		let broken = false;
		const fake = draw();
		fake.handle("list_accounts", () => {
			if (broken) throw new Error("the store is locked");
			return { accounts: [account("gmail", "work")] };
		});
		fake.handle("check_account", () => {
			throw new Error("the network is down");
		});
		await screen.findByText("gmail:work");
		fireEvent.click(screen.getByRole("button", { name: "Check" }));
		expect(await screen.findByText("the network is down")).toBeTruthy();
		broken = true;
		act(() => {
			publishChange({ workspace: "default", kind: "account", resource: "account:gmail:work" });
		});
		expect(await screen.findByText(/the store is locked/)).toBeTruthy();
		expect(screen.getByText("the network is down")).toBeTruthy();
		broken = false;
		act(() => {
			publishChange({ workspace: "default", kind: "account", resource: "account:gmail:work" });
		});
		await waitFor(() => expect(screen.queryByText(/the store is locked/)).toBeNull());
		expect(screen.getByText("the network is down")).toBeTruthy();
	});

	it("says an account that was never connected", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({
			accounts: [{ ...account("gmail", "work"), connected_at: null }],
		}));

		expect(await screen.findByText("Not connected")).toBeDefined();
	});

	it("checks one, and says what a failed check found", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({ accounts: [account("gmail", "work")] }));
		let asked: unknown = null;
		fake.handle("check_account", ({ params }) => {
			asked = params;
			return { account: "gmail:work", ok: false, problems: ["the token expired"] };
		});

		await screen.findByText("gmail:work");
		fireEvent.click(screen.getByRole("button", { name: "Check" }));

		expect(await screen.findByText("the token expired")).toBeDefined();
		// (udl takes the account's ref: its own id is not a name an account has.)
		expect(asked).toEqual({ account: "gmail:work" });
	});

	it("disconnects one only when asked, and lists again", async () => {
		const fake = draw();
		let accounts = [account("gmail", "work")];
		fake.handle("list_accounts", () => ({ accounts }));
		let asked: unknown = null;
		fake.handle("disconnect_account", ({ params }) => {
			asked = params;
			accounts = [];
			return { deleted: true, revoked: null, subscriptions: [] };
		});

		await screen.findByText("gmail:work");
		fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(within(dialog).getByRole("button", { name: "Cancel" }));

		expect(fake.calls.filter((call) => call.id === "disconnect_account")).toHaveLength(0);
		expect(screen.getByText("gmail:work")).toBeDefined();

		fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
		const again = await screen.findByRole("dialog");
		fireEvent.click(within(again).getByRole("button", { name: "Disconnect" }));

		expect(await screen.findByText("No accounts yet.")).toBeDefined();
		expect(asked).toEqual({ account: "gmail:work" });
	});

	it("connects one with its tokens, and the access it was given", async () => {
		const fake = draw(
			plugin({
				accounts: { connect: ["tokens"], access_levels: ["read", "send"], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("gmail", "work"),
			authorization_url: null,
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.click(screen.getByLabelText("send"));
		fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "refresh_token" } });
		fireEvent.click(screen.getByRole("button", { name: "Add token" }));
		fireEvent.change(screen.getByLabelText("refresh_token"), { target: { value: "s3cret" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		await waitFor(() =>
			expect(fake.calls.find((call) => call.id === "connect_account")?.body).toEqual({
				integration: "gmail",
				name: "work",
				reconnect: false,
				return_to: "/ui/w/default/accounts",
				access: ["read", "send"],
				tokens: { refresh_token: "s3cret" },
			}),
		);
	});

	it("sends the browser back to the accounts page of the workspace it is in", async () => {
		try {
			for (const workspace of ["b", "a"]) {
				window.history.replaceState({}, "", `/ui/w/${workspace}/p/github/`);
				const fake = draw(
					plugin({
						name: "github",
						accounts: { connect: ["tokens"], access_levels: [], options_schema: {} },
					}),
				);
				fake.handle("list_accounts", () => ({ accounts: [] }));
				fake.handle("connect_account", () => ({
					account: account("github", "work"),
					authorization_url: null,
				}));

				await screen.findByText("No accounts yet.");
				fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
				fireEvent.click(screen.getByRole("button", { name: "Connect" }));

				await waitFor(() =>
					expect(fake.calls.find((call) => call.id === "connect_account")?.body).toMatchObject({
						return_to: `/ui/w/${workspace}/accounts`,
					}),
				);
				cleanup();
			}
		} finally {
			window.history.replaceState({}, "", "/");
		}
	});

	it("draws the tokens udl says an account takes, with how each is shown (29.9)", async () => {
		const fake = draw(
			plugin({
				accounts: {
					connect: ["tokens"],
					access_levels: ["read"],
					options_schema: {},
					tokens_schema: {
						type: "object",
						required: ["token"],
						properties: {
							token: {
								type: "string",
								writeOnly: true,
								"x-udl-ui": {
									label: "Token",
									placeholder: "ghp_… or op://vault/item/field",
									help: "Or a 1Password reference, read when used and never stored.",
								},
							},
						},
					},
				},
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("gmail", "work"),
			authorization_url: null,
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		// (udl's hints, not a name typed by hand: the box says what goes in it.)
		expect(screen.getByPlaceholderText("ghp_… or op://vault/item/field")).toBeDefined();
		expect(
			screen.getByText("Or a 1Password reference, read when used and never stored."),
		).toBeDefined();
		fireEvent.change(screen.getByLabelText(/Token/), { target: { value: "ghp_x" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		await waitFor(() =>
			expect(fake.calls.find((call) => call.id === "connect_account")?.body).toEqual({
				integration: "gmail",
				name: "work",
				reconnect: false,
				return_to: "/ui/w/default/accounts",
				access: ["read"],
				tokens: { token: "ghp_x" },
			}),
		);
	});

	it("takes an access level off again", async () => {
		const fake = draw(
			plugin({
				accounts: { connect: ["tokens"], access_levels: ["read", "send"], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("gmail", "work"),
			authorization_url: null,
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.click(screen.getByLabelText("read"));
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		await waitFor(() =>
			expect(fake.calls.find((call) => call.id === "connect_account")?.body).toEqual({
				integration: "gmail",
				name: "work",
				reconnect: false,
				return_to: "/ui/w/default/accounts",
			}),
		);
	});

	it("leaves a token name it already has alone", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({ accounts: [] }));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "token" } });
		fireEvent.click(screen.getByRole("button", { name: "Add token" }));
		fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "token" } });
		fireEvent.click(screen.getByRole("button", { name: "Add token" }));

		// (One box, not two, and it is the one that was there.)
		expect(screen.getAllByLabelText("token")).toHaveLength(1);
	});

	it("draws nothing when the page closes while it connects", async () => {
		const fake = new FakeUdl();
		fake.handle("list_accounts", () => ({ accounts: [] }));
		const waiting: { finish?: (value: ConnectAnswer) => void } = {};
		fake.handle(
			"connect_account",
			() =>
				new Promise<ConnectAnswer>((settle) => {
					waiting.finish = settle;
				}),
		);
		const view = render(
			<>
				<AccountsTab plugin={plugin()} api={fake.api()} />
				<ConfirmHost />
			</>,
		);
		fireEvent.change(await screen.findByLabelText("Name"), { target: { value: "work" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));
		view.unmount();
		waiting.finish?.({ account: account("gmail", "work"), authorization_url: null });

		await new Promise((settle) => setTimeout(settle, 0));
		expect(fake.calls.filter((call) => call.id === "connect_account")).toHaveLength(1);
	});

	it("forgets a token that was added by mistake", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({ accounts: [] }));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Token name"), { target: { value: "wrong" } });
		fireEvent.click(screen.getByRole("button", { name: "Add token" }));
		expect(screen.getByLabelText("wrong")).toBeDefined();

		fireEvent.click(screen.getByRole("button", { name: "Forget wrong" }));

		expect(screen.queryByLabelText("wrong")).toBeNull();
	});

	it("keeps the access it starts with for the next account", async () => {
		// (What for starts at the integration's first level: connecting one account must not
		// leave the form sending none at all — with one level, the fieldset is not even shown.)
		const fake = draw(
			plugin({
				accounts: { connect: ["tokens"], access_levels: ["read", "send"], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("gmail", "work"),
			authorization_url: null,
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "one" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));
		await waitFor(() =>
			expect(fake.calls.filter((call) => call.id === "connect_account")).toHaveLength(1),
		);

		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "two" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		await waitFor(() =>
			expect(fake.calls.filter((call) => call.id === "connect_account")[1]?.body).toMatchObject({
				name: "two",
				access: ["read"],
			}),
		);
	});

	it("does not connect while a box holds what it can't read (45.44)", async () => {
		const fake = draw(
			plugin({
				accounts: {
					connect: ["tokens"],
					access_levels: ["read"],
					options_schema: {
						type: "object",
						properties: { extra: { type: "object", title: "extra" } },
					},
				},
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.change(screen.getByLabelText("extra"), { target: { value: "rc" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		expect(screen.getByRole("alert").textContent).toContain("isn't sent");
		expect(fake.calls.map((one) => one.id)).not.toContain("connect_account");
	});

	it("takes an answer without an authorization url as connected", async () => {
		// (`authorization_url` is optional in the schema: left out is no OAuth, not an OAuth
		// without a page.)
		const fake = draw(
			plugin({ accounts: { connect: ["tokens"], access_levels: ["read"], options_schema: {} } }),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({ account: account("gmail", "work") }));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		// (The accounts are read again, and the form is ready for the next one.)
		await waitFor(() =>
			expect(fake.calls.filter((call) => call.id === "list_accounts")).toHaveLength(2),
		);
		expect(screen.queryByText(/Finish connecting it in your browser/)).toBeNull();
		expect((screen.getByLabelText("Name") as HTMLInputElement).value).toBe("");
	});

	it("says Connect for a form, and Sign in only for OAuth", async () => {
		draw(plugin({ accounts: { connect: ["none"], access_levels: [], options_schema: {} } }));

		expect(await screen.findByRole("button", { name: "Connect" })).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Sign in" })).toBeNull();
	});

	it("says where an OAuth connection finishes", async () => {
		const fake = draw(
			plugin({ accounts: { connect: ["oauth"], access_levels: ["read"], options_schema: {} } }),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("gmail", "work"),
			authorization_url: "https://accounts.example/consent",
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		// (OAuth connects in the browser: the button is a sign-in, not a connect.)
		fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

		const link = await screen.findByRole("link", { name: "https://accounts.example/consent" });
		expect(link.getAttribute("href")).toBe("https://accounts.example/consent");
	});

	it("offers the ways to connect, when there is more than one", async () => {
		const fake = draw(
			plugin({
				accounts: { connect: ["oauth", "tokens"], access_levels: ["read"], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("gmail", "work"),
			authorization_url: null,
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.change(screen.getByLabelText("How"), { target: { value: "tokens" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		await waitFor(() =>
			expect(fake.calls.find((call) => call.id === "connect_account")?.body).toEqual({
				integration: "gmail",
				name: "work",
				reconnect: false,
				return_to: "/ui/w/default/accounts",
				access: ["read"],
				method: "tokens",
			}),
		);
	});

	it("shows only the options the chosen way of connecting takes, and none udl fills", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: {
					connect: ["app", "tokens"],
					access_levels: [],
					options_schema: githubOptionsSchema(),
				},
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));

		await screen.findByText("No accounts yet.");
		expect(screen.getByLabelText("For whom")).toBeDefined();
		expect(screen.getByLabelText("App name")).toBeDefined();
		expect(screen.getByLabelText("May change workflow files")).toBeDefined();
		expect(screen.queryByLabelText("Repositories")).toBeNull();
		expect(screen.queryByLabelText("app_id")).toBeNull();
		expect(screen.queryByLabelText("app_slug")).toBeNull();
		expect(screen.queryByLabelText("client_id")).toBeNull();
		expect(screen.queryByLabelText("OAuth only")).toBeNull();

		fireEvent.change(screen.getByLabelText("How"), { target: { value: "tokens" } });

		expect(screen.getByLabelText("Repositories")).toBeDefined();
		expect(screen.queryByLabelText("For whom")).toBeNull();
		expect(screen.queryByLabelText("App name")).toBeNull();
		expect(screen.queryByLabelText("May change workflow files")).toBeNull();
		expect(screen.queryByLabelText("app_id")).toBeNull();
		expect(screen.queryByLabelText("app_slug")).toBeNull();
		expect(screen.queryByLabelText("client_id")).toBeNull();
	});

	it("does not send an app option's default when connecting with a token", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: {
					connect: ["app", "tokens"],
					access_levels: [],
					options_schema: githubOptionsSchema(),
				},
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("github", "work"),
			authorization_url: null,
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.change(screen.getByLabelText("How"), { target: { value: "tokens" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		await waitFor(() =>
			expect(fake.calls.find((call) => call.id === "connect_account")?.body).toEqual({
				integration: "github",
				name: "work",
				reconnect: false,
				return_to: "/ui/w/default/accounts",
				method: "tokens",
			}),
		);
	});

	it("sends an integration's options when it has fields", async () => {
		const fake = draw(
			plugin({
				accounts: {
					connect: ["tokens"],
					access_levels: ["read"],
					options_schema: {
						type: "object",
						properties: { label: { type: "string", title: "label" } },
					},
				},
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("gmail", "work"),
			authorization_url: null,
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.change(screen.getByLabelText("label"), { target: { value: "inbox" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		await waitFor(() =>
			expect(fake.calls.find((call) => call.id === "connect_account")?.body).toEqual({
				integration: "gmail",
				name: "work",
				reconnect: false,
				return_to: "/ui/w/default/accounts",
				access: ["read"],
				options: { label: "inbox" },
			}),
		);
	});

	it("says what udl said when it refused the connection", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => {
			throw Object.assign(new Error("no"), {
				info: { message: "it refused the token", hint: "check the app's scopes" },
			});
		});

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.click(screen.getByRole("button", { name: "Connect" }));

		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toContain("it refused the token");
		expect(alert.textContent).toContain("check the app's scopes");
	});

	it("says what udl said when a check could not be made", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({ accounts: [account("gmail", "work")] }));
		fake.handle("check_account", () => {
			throw new Error("the network is down");
		});

		await screen.findByText("gmail:work");
		fireEvent.click(screen.getByRole("button", { name: "Check" }));

		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("the network is down"),
		);
	});

	it("says nothing of accounts when the plugin has none", () => {
		const fake = new FakeUdl();
		const { container } = render(
			<AccountsTab plugin={plugin({ accounts: null })} api={fake.api()} />,
		);

		expect(container.textContent).toBe("");
	});
	it("creates a GitHub App from its manifest", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [] }));
		fake.handle("connect_account", () => ({
			account: account("github", "work", { method: "app" }),
			authorization_url: "https://github.com/settings/apps/new?state=s1",
			manifest: { name: "udl-abcd", public: false },
		}));

		await screen.findByText("No accounts yet.");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "work" } });
		fireEvent.change(screen.getByLabelText("How"), { target: { value: "app" } });
		fireEvent.click(screen.getByRole("button", { name: "Create an app for udl" }));

		await waitFor(() =>
			expect(fake.calls.find((call) => call.id === "connect_account")?.body).toMatchObject({
				integration: "github",
				name: "work",
				method: "app",
			}),
		);
		const form = (await screen.findByRole("button", { name: "Continue to GitHub" })).closest(
			"form",
		);
		expect(form?.getAttribute("action")).toBe("https://github.com/settings/apps/new?state=s1");
		expect(form?.querySelector('input[name="manifest"]')?.getAttribute("value")).toBe(
			JSON.stringify({ name: "udl-abcd", public: false }),
		);
	});

	it("chooses the repos an app may use and saves them", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({
			accounts: [
				account("github", "work", {
					method: "app",
					options: { app_slug: "udl-abcd", repos: [] },
				}),
			],
		}));
		fake.handle("github_installations", () => ({
			installations: [{ id: 42, account: "acme", repos: ["acme/widgets"], suspended: false }],
		}));
		fake.handle("set_account", () => account("github", "work", { method: "app" }));

		await screen.findByText("github:work");
		expect(
			screen.getByRole("link", { name: "Install the app on GitHub" }).getAttribute("href"),
		).toBe("https://github.com/apps/udl-abcd/installations/new");
		fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));

		const box = await screen.findByRole("checkbox", { name: "acme/widgets" });
		fireEvent.click(box);
		fireEvent.click(screen.getByRole("button", { name: "Save the repos" }));

		await waitFor(() => {
			const saved = fake.calls.find((call) => call.id === "set_account");
			expect(saved?.body).toEqual({ options: { repos: ["acme/widgets"] } });
			expect(saved?.params).toEqual({ account: "github:work" });
		});
	});
});

describe("accounts: what a person sees at the edges", () => {
	it("chooses no repos when the app has no repos option and skips suspended installations", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({
			accounts: [account("github", "work", { method: "app", options: { app_slug: "udl-abcd" } })],
		}));
		fake.handle("github_installations", () => ({
			installations: [
				{ id: 1, account: "acme", repos: ["acme/old"], suspended: true },
				{ id: 2, account: "acme", repos: [], suspended: false },
			],
		}));

		await screen.findByText("github:work");
		fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
		expect(
			await screen.findByText(
				"No installation yet. Install the app on GitHub first, then come back.",
			),
		).toBeDefined();
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		expect(screen.queryByText("Choose the repos for github:work")).toBeNull();
	});

	it("lists no installations when udl sends none, and skips an installation without repos", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({
			accounts: [account("github", "work", { method: "app", options: {} })],
		}));
		fake.handle("github_installations", () => ({
			installations: [{ id: 1, account: "acme", suspended: false }],
		}));

		await screen.findByText("github:work");
		fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
		expect(
			await screen.findByText(
				"No installation yet. Install the app on GitHub first, then come back.",
			),
		).toBeDefined();
	});

	it("says why saving repos failed with a hint", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({
			accounts: [account("github", "work", { method: "app", options: {} })],
		}));
		fake.handle("github_installations", () => ({
			installations: [{ id: 42, account: "acme", repos: ["acme/widgets"], suspended: false }],
		}));
		fake.handle("set_account", () => {
			throw Object.assign(new Error("no"), {
				info: { message: "it could not be saved", hint: "try again" },
			});
		});

		await screen.findByText("github:work");
		fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
		await screen.findByRole("checkbox", { name: "acme/widgets" });
		fireEvent.click(screen.getByRole("button", { name: "Save the repos" }));
		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toContain("it could not be saved");
		expect(alert.textContent).toContain("try again");
	});

	it("forgets a checked account on disconnect and does not show an old ok for a new account of the same name", async () => {
		const fake = draw();
		let accounts = [account("gmail", "work")];
		fake.handle("list_accounts", () => ({ accounts }));
		fake.handle("check_account", () => ({ ok: true, problems: [] }));
		fake.handle("disconnect_account", () => {
			accounts = [account("gmail", "work", { connected_at: null })];
			return { deleted: true, revoked: null, subscriptions: [] };
		});

		await screen.findByText("gmail:work");
		fireEvent.click(screen.getByRole("button", { name: "Check" }));
		expect(await screen.findByText("ok")).toBeDefined();
		fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(within(dialog).getByRole("button", { name: "Disconnect" }));
		expect(await screen.findByText("Not connected")).toBeDefined();
		expect(screen.queryByText("ok")).toBeNull();
		expect(fake.calls.filter((call) => call.id === "list_accounts")).toHaveLength(2);
	});
	it("says what udl said when disconnecting is refused", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({ accounts: [account("gmail", "work")] }));
		fake.handle("disconnect_account", () => {
			throw new Error("the account is in use");
		});

		await screen.findByText("gmail:work");
		fireEvent.click(screen.getByRole("button", { name: "Disconnect" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(within(dialog).getByRole("button", { name: "Disconnect" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("the account is in use"),
		);
	});

	it("says an error with no hint plainly", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => {
			throw Object.assign(new Error("no"), { info: { message: "nothing to list" } });
		});

		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toBe("nothing to list");
	});

	it("says a failed check with no problems is a problem", async () => {
		const fake = draw();
		fake.handle("list_accounts", () => ({ accounts: [account("gmail", "work")] }));
		fake.handle("check_account", () => ({ ok: false }));

		await screen.findByText("gmail:work");
		fireEvent.click(screen.getByRole("button", { name: "Check" }));
		expect(await screen.findByText("a problem")).toBeDefined();
	});

	it("reads no installations when udl sends none", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({
			accounts: [account("github", "work", { method: "app", options: {} })],
		}));
		fake.handle("github_installations", () => ({}));

		await screen.findByText("github:work");
		fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
		expect(
			await screen.findByText(
				"No installation yet. Install the app on GitHub first, then come back.",
			),
		).toBeDefined();
	});
});

describe("accounts: more edges", () => {
	it("shows an em dash for no access and an empty token field", async () => {
		const fake = draw(
			plugin({
				accounts: {
					connect: ["tokens"],
					access_levels: ["read"],
					options_schema: {},
					tokens_schema: {
						type: "object",
						properties: { token: { type: "string", "x-udl-ui": { label: "Token" } } },
					},
				},
			}),
		);
		fake.handle("list_accounts", () => ({ accounts: [account("gmail", "work", { access: [] })] }));
		expect(await screen.findByText("—")).toBeDefined();
		expect((screen.getByLabelText("Token") as HTMLInputElement).value).toBe("");
	});

	it("lets a repo be unticked", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		fake.handle("list_accounts", () => ({
			accounts: [
				account("github", "work", {
					method: "app",
					options: { app_slug: "udl-abcd", repos: ["acme/widgets"] },
				}),
			],
		}));
		fake.handle("github_installations", () => ({
			installations: [{ id: 42, account: "acme", repos: ["acme/widgets"], suspended: false }],
		}));
		await screen.findByText("github:work");
		fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
		const box = await screen.findByRole("checkbox", { name: "acme/widgets" });
		fireEvent.click(box);
		expect((box as HTMLInputElement).checked).toBe(false);
	});

	it("closes the repo chooser if its account disappears", async () => {
		const fake = draw(
			plugin({
				name: "github",
				accounts: { connect: ["app", "tokens"], access_levels: [], options_schema: {} },
			}),
		);
		let accounts = [account("github", "work", { method: "app", options: {} })];
		fake.handle("list_accounts", () => ({ accounts }));
		fake.handle("github_installations", () => ({ installations: [] }));
		fake.handle("connect_account", () => {
			accounts = [];
			return { account: account("github", "second"), authorization_url: null };
		});
		await screen.findByText("github:work");
		fireEvent.click(screen.getByRole("button", { name: "Choose the repos" }));
		await screen.findByText("Choose the repos for github:work");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "second" } });
		fireEvent.click(screen.getByRole("button", { name: "Create an app for udl" }));
		await waitFor(() => expect(screen.queryByText("Choose the repos for github:work")).toBeNull());
	});
});
