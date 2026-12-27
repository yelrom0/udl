import { spawn } from "node:child_process";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { defineConfig } from "@playwright/test";
import { SIGNED_IN } from "./e2e/helpers";

// The repo root, wherever this file is: `web/` sits in it.
const repo = resolve(dirname(fileURLToPath(import.meta.url)), "..");

// Ports for the run, reserved by `tests/support/ports.py`: below the kernel's own range and
// held by a lock file for as long as this helper lives. The helper is a child of the Playwright
// process: it keeps its locks until this process exits (or its stdin closes), so no other run
// can take a port between here and the harness's bind. Never a fixed one: 8765 is udl's own
// default, where the developer's `udl serve` may be answering, and two worktrees' runs at once
// must not meet.
function reservedPorts(count: number): Promise<number[]> {
	return new Promise((resolvePorts, reject) => {
		const helper = spawn(
			resolve(repo, ".venv/bin/python"),
			["-m", "support.ports", String(count)],
			{
				cwd: repo,
				env: {
					...process.env,
					PYTHONPATH: resolve(repo, "tests"),
					PYTHONDONTWRITEBYTECODE: "1",
				},
				stdio: ["pipe", "pipe", "inherit"],
			},
		);
		if (helper.stdout === null) {
			helper.kill();
			reject(new Error("support.ports has no output pipe"));
			return;
		}
		let output = "";
		let done = false;
		const fail = (error: Error) => {
			if (done) return;
			done = true;
			helper.kill();
			reject(error);
		};
		helper.once("error", fail);
		helper.once("exit", (code, signal) => {
			if (!done) {
				fail(new Error(`support.ports exited (${code ?? signal}) before giving ${count} ports`));
			}
		});
		helper.stdout.setEncoding("utf8");
		helper.stdout.on("data", (chunk: string) => {
			if (done) return;
			output += chunk;
			// (Only a line that ends in a newline is a whole port: a last line still being
			// written could be "40" of "4000".)
			const complete = output.split("\n").slice(0, -1);
			if (complete.length < count) return;
			const ports = complete.slice(0, count).map(Number);
			if (ports.some((one) => !Number.isInteger(one) || one <= 0)) {
				fail(new Error(`support.ports gave bad ports: ${output.trim()}`));
				return;
			}
			done = true;
			helper.stdout?.destroy();
			helper.unref();
			resolvePorts(ports);
		});
		process.once("exit", () => helper.kill());
	});
}

// One port for the whole run: picked here, and put in the environment so anything that reads
// this file again (Playwright's workers) gets the same one. `baseURL`, `webServer.url` and the
// harness's `--port` are all it.
const portNames = [
	"UDL_E2E_PORT",
	"UDL_E2E_CONTROLS",
	"UDL_E2E_HUB_PORT",
	"UDL_E2E_HUB_CONTROLS",
] as const;
const missingPorts = portNames.filter((name) => !process.env[name]);
if (missingPorts.length > 0) {
	const picked = await reservedPorts(missingPorts.length);
	for (const [index, name] of missingPorts.entries()) {
		const value = picked[index];
		if (value === undefined) throw new Error("support.ports gave too few ports");
		process.env[name] = String(value);
	}
}
const port = Number(process.env.UDL_E2E_PORT);
const url = `http://127.0.0.1:${port}`;
// (The fake GitHub's address and token, written by the harness where this run alone can see:
// a path of this run's own, so two runs — two worktrees — never overwrite each other's. Set in
// the environment, as the ports are, so the workers' re-import of this file reads the same one.)
const uid = typeof process.getuid === "function" ? process.getuid() : "unknown";
const githubFile =
	process.env.UDL_E2E_GITHUB ?? join(tmpdir(), `udl-e2e-github-${uid}-${port}.json`);
process.env.UDL_E2E_GITHUB = githubFile;

// The harness's control API (what a test asks a fake to answer with next), on a port of its own:
// 29.12's chat writes the turns a scripted harness runs, so a spec reaches it directly.
const controls = Number(process.env.UDL_E2E_CONTROLS);

// A second udl for the people pages (32.4): the same harness with `--hub`, so sign-in, invitations
// and accounts have a hub to answer them. It has ports of its own, and its own fake GitHub file,
// since the main harness writes that file too.
const hubPort = Number(process.env.UDL_E2E_HUB_PORT);
const hubControls = Number(process.env.UDL_E2E_HUB_CONTROLS);
const hubGithubFile =
	process.env.UDL_E2E_HUB_GITHUB ?? join(tmpdir(), `udl-e2e-hub-github-${uid}-${hubPort}.json`);
process.env.UDL_E2E_HUB_GITHUB = hubGithubFile;

// Playwright's version is pinned to the Python Playwright's (uv.lock: 1.63.0), so both use the
// one Chromium in ~/.cache/ms-playwright.
export default defineConfig({
	testDir: "./e2e",
	globalTeardown: "./e2e/global-teardown.ts",
	reporter: [["list"], ["./e2e/projects-reporter.ts"]],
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
			gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
			timeout: 120_000,
		},
		{
			command: `PYTHONPATH=tests ${resolve(repo, ".venv/bin/python")} -u -m support.e2e --port ${hubPort} --controls ${hubControls} --hub`,
			url: `http://127.0.0.1:${hubPort}/docs`,
			cwd: repo,
			env: { ...process.env, UDL_E2E_GITHUB: hubGithubFile },
			reuseExistingServer: false,
			gracefulShutdown: { signal: "SIGTERM", timeout: 10_000 },
			timeout: 120_000,
		},
	],
});
