import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { expect, test } from "@playwright/test";
import {
	API_KEY,
	acceptPasswordInvite,
	addVirtualAuthenticator,
	gotoWorkspace,
	hub,
	INITIALIZE,
	MCP_HEADERS,
	mcpInitialize,
	registerClient,
	SIGNED_OUT,
	section,
	seedProject,
	signOut,
	startAuthorization,
	unique,
} from "./helpers";

/**
 * Phase 32, end to end, on a real hub: a hub admin invites somebody from the generated
 * Invitations page; they accept and sign in with a passkey, make a personal token, run the real
 * CLI as their own process against the hub, connect a program to `/w/default/mcp` through OAuth,
 * and are then disabled: session, personal token and program token are refused.
 */

test.use({ storageState: SIGNED_OUT });

const REPO = resolve(dirname(fileURLToPath(import.meta.url)), "../..");

function runCli(
	args: string[],
	env: NodeJS.ProcessEnv,
	input?: string,
): { status: number; stdout: string; stderr: string } {
	const cli = join(REPO, ".venv/bin/udl");
	const result = spawnSync(cli, args, {
		cwd: REPO,
		env,
		encoding: "utf8",
		input,
		timeout: 30_000,
	});
	return {
		status: result.status ?? -1,
		stdout: result.stdout ?? "",
		stderr: result.stderr ?? "",
	};
}

test("Phase 32: invitation, passkey, token, CLI, OAuth MCP, then disabled", async ({
	page,
	playwright,
	browser,
}, testInfo) => {
	test.skip(testInfo.project.name === "dark", "one theme is enough");
	const { url } = hub();

	// The hub admin is bootstrapped with the hub's owner key, then signs in as a person.
	const adminHandle = unique("admin");
	const adminPassword = "correct horse battery";
	const adminContext = await browser.newContext({
		baseURL: url,
		colorScheme: "light",
		storageState: SIGNED_OUT,
	});
	const adminPage = await adminContext.newPage();
	let cliRoot: string | null = null;
	try {
		await acceptPasswordInvite(adminPage, adminHandle, adminPassword, {
			name: "Hub Admin",
			role: "member",
			hubAdmin: true,
		});
		for (const name of ["Members", "Invitations", "Tokens", "Hub", "Account"]) {
			await expect(adminPage.getByRole("link", { name, exact: true })).toBeVisible();
		}

		// 1. The hub admin invites the person from the generated Invitations page.
		const handle = unique("phase");
		const email = `${handle}@example.com`;
		await adminPage.getByRole("link", { name: "Invitations", exact: true }).click();
		await expect(adminPage.getByRole("heading", { name: "Invitations", level: 2 })).toBeVisible();
		const inviteCard = adminPage.locator("article").filter({
			has: adminPage.getByRole("heading", { name: "Invite somebody" }),
		});
		await inviteCard.getByLabel("Workspace").fill("default");
		await inviteCard.getByLabel("Email address").fill(email);
		// (A workspace member reads every project of the workspace; a guest reads only the
		// projects their project role names, so the guest role is what gives a project they may
		// not read.)
		await inviteCard.getByLabel("Role").selectOption("guest");
		const [inviteResponse] = await Promise.all([
			adminPage.waitForResponse(
				(response) =>
					response.url().endsWith("/hub/invites") && response.request().method() === "POST",
			),
			inviteCard.getByRole("button", { name: "Run" }).click(),
		]);
		const inviteLink = ((await inviteResponse.json()) as { link: string }).link;
		const inviteToken = inviteLink.split("#")[1] ?? "";
		expect(inviteToken.length).toBeGreaterThan(10);
		await expect(inviteCard).toContainText(inviteLink);

		// Projects: alpha is theirs (viewer), beta is not.
		await seedProject(page, url, "default", "alpha", "a1", "Alpha screens", "Alpha work", handle);
		await seedProject(page, url, "default", "beta", "b1", "Beta screens", "Beta work");

		// 2. They open the link, accept with a passkey, sign out and sign in again with it.
		await gotoWorkspace(page, `${url}/ui/invite#${inviteToken}`);
		await expect(page.getByRole("heading", { name: "Join default" })).toBeVisible();
		await addVirtualAuthenticator(page);
		await page.getByLabel("Handle").fill(handle);
		await page.getByLabel("Name").fill("Phase Person");
		await page.getByRole("button", { name: "Use a passkey (recommended)" }).click();
		await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
		await expect(page.getByText(`@${handle}`)).toBeVisible();

		await signOut(page);
		await page.getByLabel("Handle or email").fill(handle);
		await page.getByRole("button", { name: "Use a passkey" }).click();
		await expect(page.getByRole("button", { name: "Sign out" })).toBeVisible();

		// 3. They make a personal token on the account page.
		await gotoWorkspace(page, `${url}/ui/account`);
		await expect(page.getByRole("heading", { level: 1, name: "Account" })).toBeVisible();
		const tokens = section(page, "Personal tokens");
		await tokens.getByLabel("Token name").fill("phase32-laptop");
		await tokens.getByRole("button", { name: "Make token" }).click();
		await expect(page.getByText("Token created.")).toBeVisible();
		await expect(page.getByText("Copy this token now. It will not be shown again.")).toBeVisible();
		const shown = tokens.locator(".alert-warning code");
		await expect(shown).toBeVisible();
		const personalToken = ((await shown.textContent()) ?? "").trim();
		expect(personalToken.length).toBeGreaterThan(10);

		// 4. Another machine: the real CLI, its own empty folders and secret store, `udl login`
		// with the token on stdin (never in argv), then `udl --hub ... orch tasks --json`.
		cliRoot = mkdtempSync(join(tmpdir(), "udl-phase32-"));
		const configDir = join(cliRoot, "config", "udl");
		const dataDir = join(cliRoot, "data", "udl");
		const stateDir = join(cliRoot, "state");
		const runtimeDir = join(cliRoot, "runtime");
		for (const directory of [configDir, dataDir, stateDir, runtimeDir]) {
			mkdirSync(directory, { recursive: true });
		}
		const config = join(cliRoot, "config.toml");
		// (A memory secret store cannot survive from `udl login` to the next process; the file
		// store lives in this test's own temporary home and is removed below.)
		writeFileSync(
			config,
			`[secrets]\nstore = "file"\nfile = ${JSON.stringify(join(cliRoot, "secrets.json"))}\n`,
		);
		// (Another machine: no UDL_* variable from this one, and every XDG folder of its own.)
		const inherited = Object.fromEntries(
			Object.entries(process.env).filter(([name]) => !name.startsWith("UDL_")),
		);
		const cliEnv: NodeJS.ProcessEnv = {
			...inherited,
			HOME: cliRoot,
			XDG_CONFIG_HOME: join(cliRoot, "config"),
			XDG_DATA_HOME: join(cliRoot, "data"),
			XDG_CACHE_HOME: join(cliRoot, "cache"),
			XDG_STATE_HOME: stateDir,
			XDG_RUNTIME_DIR: runtimeDir,
			UDL_CONFIG: config,
		};
		const loggedIn = runCli(
			["login", url, "--name", "phasehub", "--token"],
			cliEnv,
			`${personalToken}\n`,
		);
		expect(loggedIn.status, `${loggedIn.stdout}\n${loggedIn.stderr}`).toBe(0);
		expect(loggedIn.stdout).not.toContain(personalToken);
		expect(loggedIn.stderr).not.toContain(personalToken);
		const listed = runCli(["--hub", "phasehub", "orch", "tasks", "--json"], cliEnv);
		expect(listed.status, `${listed.stdout}\n${listed.stderr}`).toBe(0);
		const tasks = JSON.parse(listed.stdout) as {
			project: string;
			tasks: { key: string; title: string }[];
		};
		expect(tasks.project).toBe("alpha");
		expect(tasks.tasks.map((task) => task.title)).toContain("Alpha work");
		expect(tasks.tasks.map((task) => task.title)).not.toContain("Beta work");
		expect(listed.stdout).not.toContain("Beta work");

		// 32.17: a guest may not connect MCP clients; the admin makes them a member for the OAuth
		// part, after the guest project visibility the CLI step checked.
		const promoted = await fetch(`${url}/hub/members/${handle}`, {
			method: "PUT",
			headers: { "Content-Type": "application/json", "X-API-Key": API_KEY },
			body: JSON.stringify({ workspace: "default", role: "member" }),
		});
		expect(promoted.status, await promoted.text()).toBe(200);

		// 5. A program connects to /w/default/mcp: 401 -> resource metadata -> registration ->
		// the consent page in the browser as that person -> code with PKCE -> token -> one tool
		// call.
		const unauthenticated = await playwright.request.newContext({ baseURL: url });
		let clientId: string;
		let serverMetadata = {
			registration_endpoint: "",
			authorization_endpoint: "",
			token_endpoint: "",
		};
		try {
			const refused = await unauthenticated.post("/w/default/mcp", {
				headers: MCP_HEADERS,
				data: INITIALIZE,
			});
			expect(refused.status()).toBe(401);
			const challenge = refused.headers()["www-authenticate"] ?? "";
			const metadataMatch = /resource_metadata="([^"]+)"/.exec(challenge);
			expect(metadataMatch, challenge).not.toBeNull();
			const metadataUrl = metadataMatch?.[1] ?? "";
			const metadata = await unauthenticated.get(metadataUrl);
			const metadataText = await metadata.text();
			expect(metadata.status(), metadataText).toBe(200);
			const resource = JSON.parse(metadataText) as {
				resource: string;
				authorization_servers: string[];
			};
			expect(resource.resource).toBe(`${url}/w/default/mcp`);
			expect(resource.authorization_servers).toEqual([url]);
			const server = await unauthenticated.get(
				`${resource.authorization_servers[0]}/.well-known/oauth-authorization-server`,
			);
			const serverText = await server.text();
			expect(server.status(), serverText).toBe(200);
			serverMetadata = JSON.parse(serverText) as typeof serverMetadata;
			clientId = await registerClient(playwright, url, {
				endpoint: serverMetadata.registration_endpoint,
				name: "Phase 32 app",
			});
		} finally {
			await unauthenticated.dispose();
		}
		const { requestId, verifier } = await startAuthorization(
			playwright,
			url,
			clientId,
			"phase32-oauth",
			{ endpoint: serverMetadata.authorization_endpoint },
		);
		await gotoWorkspace(page, `${url}/ui/authorize#${requestId}`);
		await expect(
			page.getByRole("heading", { name: "Allow Phase 32 app to connect?" }),
		).toBeVisible();
		await page.getByRole("button", { name: "Allow", exact: true }).click();
		await expect(
			page.getByRole("heading", { name: "Where is Phase 32 app running?" }),
		).toBeVisible();
		const continueLink = page.getByRole("link", { name: "Continue to Phase 32 app" });
		await expect(continueLink).toHaveAttribute("target", "_blank");
		const [opened] = await Promise.all([page.context().waitForEvent("page"), continueLink.click()]);
		await opened.waitForURL(/\/ui\/w\/default\/account\?code=/);
		const returned = new URL(opened.url());
		const code = returned.searchParams.get("code") ?? "";
		expect(code).not.toBe("");
		expect(returned.searchParams.get("state")).toBe("phase32-oauth");

		const exchange = await playwright.request.newContext({ baseURL: url });
		let accessToken = "";
		let refreshToken = "";
		try {
			const exchanged = await exchange.post(serverMetadata.token_endpoint, {
				form: {
					grant_type: "authorization_code",
					code,
					redirect_uri: `${url}/ui/account`,
					client_id: clientId,
					code_verifier: verifier,
					resource: `${url}/w/default/mcp`,
				},
			});
			const exchangedText = await exchanged.text();
			expect(exchanged.status(), exchangedText).toBe(200);
			const granted = JSON.parse(exchangedText) as {
				access_token: string;
				refresh_token: string;
			};
			accessToken = granted.access_token;
			refreshToken = granted.refresh_token;
			expect(accessToken).not.toBe("");
			expect(refreshToken).not.toBe("");

			const started = await mcpInitialize(playwright, url, accessToken);
			expect(started.status).toBe(200);
			const session = started.session ?? "";
			expect(session).not.toBe("");
			const called = await exchange.post("/w/default/mcp", {
				headers: {
					...MCP_HEADERS,
					Authorization: `Bearer ${accessToken}`,
					"mcp-session-id": session,
				},
				data: {
					jsonrpc: "2.0",
					id: 2,
					method: "tools/call",
					params: { name: "orch_list_tasks", arguments: { project: "alpha" } },
				},
			});
			const calledText = await called.text();
			expect(called.status(), calledText).toBe(200);
			const payload = called.headers()["content-type"]?.includes("text/event-stream")
				? JSON.parse(
						(calledText.split(/\r?\n/).find((line) => line.startsWith("data:")) ?? "data: {}")
							.replace(/^data:\s*/, "")
							.trim(),
					)
				: JSON.parse(calledText);
			const result = (payload as { result?: { isError?: boolean; content?: { text?: string }[] } })
				.result;
			expect(result?.isError ?? false).toBe(false);
			const answer = JSON.stringify(result);
			expect(answer).toContain("Alpha work");
			expect(answer).not.toContain("Beta work");

			// Refresh before the disable: the new access token works for one call, and the
			// rotated refresh token is the one that must fail after the person is disabled.
			const refreshed = await exchange.post(serverMetadata.token_endpoint, {
				form: {
					grant_type: "refresh_token",
					refresh_token: refreshToken,
					client_id: clientId,
					resource: `${url}/w/default/mcp`,
				},
			});
			const refreshedText = await refreshed.text();
			expect(refreshed.status(), refreshedText).toBe(200);
			const rotated = JSON.parse(refreshedText) as {
				access_token: string;
				refresh_token: string;
			};
			accessToken = rotated.access_token;
			refreshToken = rotated.refresh_token;
			expect(accessToken).not.toBe("");
			expect(refreshToken).not.toBe("");
			const refreshedCall = await mcpInitialize(playwright, url, accessToken);
			expect(refreshedCall.status).toBe(200);
		} finally {
			await exchange.dispose();
		}

		// 6. The admin disables the person on the generated Hub page; their session, personal
		// token and the program's token are refused at the next request.
		await adminPage.getByRole("link", { name: "Hub", exact: true }).click();
		await expect(adminPage.getByRole("heading", { name: "Hub", level: 2 })).toBeVisible();
		const disableCard = adminPage.locator("article").filter({
			has: adminPage.getByRole("heading", { name: "Disable a user" }),
		});
		await disableCard.getByRole("textbox", { name: "User" }).fill(handle);
		const [disableResponse] = await Promise.all([
			adminPage.waitForResponse(
				(response) =>
					response.url().endsWith(`/hub/users/${handle}/disable`) &&
					response.request().method() === "POST",
			),
			disableCard.getByRole("button", { name: "Run" }).click(),
		]);
		const disableText = await disableResponse.text();
		expect(disableResponse.status(), disableText).toBe(200);
		await expect(disableCard.getByRole("alert")).toHaveCount(0);

		const sessionRefused = await page.request.get(`${url}/auth/account`);
		expect(sessionRefused.status()).toBe(401);
		const afterDisable = runCli(["--hub", "phasehub", "orch", "tasks", "--json"], cliEnv);
		expect(afterDisable.status).not.toBe(0);
		expect(`${afterDisable.stdout}\n${afterDisable.stderr}`).toMatch(
			/401|Unauthorized|unauthorized|revoked/,
		);
		const programRefused = await mcpInitialize(playwright, url, accessToken);
		expect(programRefused.status).toBe(401);
		const refreshContext = await playwright.request.newContext({ baseURL: url });
		try {
			const refusedRefresh = await refreshContext.post(serverMetadata.token_endpoint, {
				form: {
					grant_type: "refresh_token",
					refresh_token: refreshToken,
					client_id: clientId,
					resource: `${url}/w/default/mcp`,
				},
			});
			const refusedText = await refusedRefresh.text();
			expect(refusedRefresh.status(), refusedText).toBe(400);
			expect((JSON.parse(refusedText) as { error?: string }).error).toBe("invalid_grant");
		} finally {
			await refreshContext.dispose();
		}
	} finally {
		await adminContext.close();
		if (cliRoot !== null) {
			rmSync(cliRoot, { recursive: true, force: true });
		}
	}
});
