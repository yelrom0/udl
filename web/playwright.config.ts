import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";
import { SIGNED_IN } from "./e2e/helpers";

// The repo root, wherever this file is: `web/` sits in it.
const repo = resolve(dirname(fileURLToPath(import.meta.url)), "..");

// A port nothing is listening on, picked by the OS. Never a fixed one: 8765 is udl's own
// default, where the developer's `udl serve` may be answering, and two worktrees' runs at once
// must not meet.
async function freePort(): Promise<number> {
	const server = createServer();
	await new Promise<void>((listening) => server.listen(0, "127.0.0.1", listening));
	const address = server.address();
	await new Promise<void>((closed, failed) =>
		server.close((error) => (error ? failed(error) : closed())),
	);
	if (address === null || typeof address === "string") throw new Error("the OS gave no port");
	return address.port;
}

// One port for the whole run: picked here, and put in the environment so anything that reads
// this file again (Playwright's workers) gets the same one. `baseURL`, `webServer.url` and the
// harness's `--port` are all it.
const port = process.env.UDL_E2E_PORT ? Number(process.env.UDL_E2E_PORT) : await freePort();
process.env.UDL_E2E_PORT = String(port);
const url = `http://127.0.0.1:${port}`;
// (The fake GitHub's address and token, written by the harness where this run alone can see:
// a path of this run's own, so two runs — two worktrees — never overwrite each other's. Set in
// the environment, as the ports are, so the workers' re-import of this file reads the same one.)
const githubFile = process.env.UDL_E2E_GITHUB ?? join(tmpdir(), `udl-e2e-github-${port}.json`);
process.env.UDL_E2E_GITHUB = githubFile;

// The harness's control API (what a test asks a fake to answer with next), on a port of its own:
// 29.12's chat writes the turns a scripted harness runs, so a spec reaches it directly.
const controls = process.env.UDL_E2E_CONTROLS
	? Number(process.env.UDL_E2E_CONTROLS)
	: await freePort();
process.env.UDL_E2E_CONTROLS = String(controls);

// A second udl for the people pages (32.4): the same harness with `--hub`, so sign-in, invitations
// and accounts have a hub to answer them. It has ports of its own, and its own fake GitHub file,
// since the main harness writes that file too.
const hubPort = process.env.UDL_E2E_HUB_PORT
	? Number(process.env.UDL_E2E_HUB_PORT)
	: await freePort();
process.env.UDL_E2E_HUB_PORT = String(hubPort);
const hubControls = process.env.UDL_E2E_HUB_CONTROLS
	? Number(process.env.UDL_E2E_HUB_CONTROLS)
	: await freePort();
process.env.UDL_E2E_HUB_CONTROLS = String(hubControls);
const hubGithubFile =
	process.env.UDL_E2E_HUB_GITHUB ?? join(tmpdir(), `udl-e2e-hub-github-${hubPort}.json`);
process.env.UDL_E2E_HUB_GITHUB = hubGithubFile;

// Playwright's version is pinned to the Python Playwright's (uv.lock: 1.63.0), so both use the
// one Chromium in ~/.cache/ms-playwright.
export default defineConfig({
	testDir: "./e2e",
	fullyParallel: false,
	workers: 1,
	use: {
		baseURL: url,
		browserName: "chromium",
		trace: "retain-on-failure",
	},
	projects: [
		// (One sign-in for the run, in a browser of its own: `auth.setup.ts`.)
		{ name: "setup", testMatch: /auth\.setup\.ts/ },
		{
			name: "light",
			use: { colorScheme: "light", storageState: SIGNED_IN },
			dependencies: ["setup"],
		},
		{
			name: "dark",
			use: { colorScheme: "dark", storageState: SIGNED_IN },
			dependencies: ["setup"],
		},
	],
	webServer: [
		{
			// (The venv's Python, not `uv run`: Playwright's webServer stops it with SIGTERM, and
			// it must reach the server itself, not the `uv` in front of it. An absolute path, since
			// the venv compares its `sys.prefix` against it; `cwd` is the repo root, where the
			// server's udl runs.)
			command: `PYTHONPATH=tests ${resolve(repo, ".venv/bin/python")} -u -m support.e2e --port ${port} --controls ${controls}`,
			url: `${url}/docs`,
			cwd: repo,
			// (Always: a server Playwright did not start is not the one under test. The harness's
			// own is isolated in a temp dir; a stray one on this port could be the developer's udl,
			// with their own data.)
			reuseExistingServer: false,
			// (A graceful stop: the server's own SIGTERM handler runs, so its `with` removes the
			// run's temporary home — a SIGKILL leaves 277 files behind, and /tmp's inodes filled.)
			gracefulShutdown: { signal: "SIGTERM", timeout: 5000 },
			timeout: 120_000,
		},
		{
			command: `PYTHONPATH=tests ${resolve(repo, ".venv/bin/python")} -u -m support.e2e --port ${hubPort} --controls ${hubControls} --hub`,
			url: `http://127.0.0.1:${hubPort}/docs`,
			cwd: repo,
			env: { ...process.env, UDL_E2E_GITHUB: hubGithubFile },
			reuseExistingServer: false,
			gracefulShutdown: { signal: "SIGTERM", timeout: 5000 },
			timeout: 120_000,
		},
	],
});
