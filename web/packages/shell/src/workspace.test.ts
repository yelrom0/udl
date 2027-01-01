import { afterEach, describe, expect, it, vi } from "vitest";
import {
	basePath,
	currentWorkspace,
	readWorkspaces,
	routeToWorkspace,
	samePageIn,
	scopedKey,
	setCurrentWorkspace,
	WORKSPACE_HEADER,
	withWorkspaceQuery,
	workspaceFetch,
	workspaceFreePath,
	workspaceFromLocation,
	workspacePath,
} from "./workspace";

afterEach(() => {
	vi.unstubAllGlobals();
	setCurrentWorkspace(null);
	window.history.replaceState({}, "", "/");
});

describe("the workspace a page shows", () => {
	it("is default outside a workspace address and the chosen one inside", () => {
		expect(currentWorkspace()).toBe("default");
		setCurrentWorkspace("acme");
		expect(currentWorkspace()).toBe("acme");
		expect(workspacePath("acme", "/tasks")).toBe("/ui/w/acme/tasks");
		expect(workspacePath("acme")).toBe("/ui/w/acme/");
		expect(workspacePath("acme", "tasks")).toBe("/ui/w/acme/tasks");
	});

	it("puts the workspace header on same-origin requests only", async () => {
		const fetch = vi.fn(
			async (_input: RequestInfo | URL, _init?: RequestInit) => new Response("{}"),
		);
		vi.stubGlobal("fetch", fetch);
		setCurrentWorkspace("acme");
		await workspaceFetch("/sites?limit=1");
		expect(fetch).toHaveBeenCalledTimes(1);
		const first = fetch.mock.calls[0];
		expect(first?.[0]).toBe("/sites?limit=1");
		expect(new Headers(first?.[1]?.headers).get(WORKSPACE_HEADER)).toBe("acme");
		await workspaceFetch("https://elsewhere.example/x");
		const second = fetch.mock.calls[1];
		expect(second?.[0]).toBe("https://elsewhere.example/x");
		expect(new Headers(second?.[1]?.headers).get(WORKSPACE_HEADER)).toBeNull();
	});

	it("adds the workspace to a stream's address only when it is not default", () => {
		expect(withWorkspaceQuery("/events/stream")).toBe("/events/stream");
		setCurrentWorkspace("acme");
		expect(withWorkspaceQuery("/events/stream")).toBe("/events/stream?workspace=acme");
		expect(withWorkspaceQuery("/events/stream?types=x")).toBe(
			"/events/stream?types=x&workspace=acme",
		);
		expect(withWorkspaceQuery("/events/stream?workspace=other")).toBe(
			"/events/stream?workspace=other",
		);
		expect(withWorkspaceQuery("/events/stream?myworkspace=x")).toBe(
			"/events/stream?myworkspace=x&workspace=acme",
		);
		expect(withWorkspaceQuery("/events/stream?q=workspace=y")).toBe(
			"/events/stream?q=workspace=y&workspace=acme",
		);
		expect(withWorkspaceQuery("/events/stream?x=1#tail")).toBe(
			"/events/stream?x=1&workspace=acme#tail",
		);
	});

	it("scopes what the browser keeps by the page's workspace", () => {
		expect(scopedKey("udl.panels")).toBe("udl.panels");
		window.history.replaceState({}, "", "/ui/w/acme/tasks");
		expect(scopedKey("udl.panels")).toBe("udl.panels:acme");
		window.history.replaceState({}, "", "/ui/w/default/tasks");
		expect(scopedKey("udl.panels")).toBe("udl.panels");
	});

	it("reads the workspace list from the session", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["acme", 3, "other"] }))),
		);
		expect(await readWorkspaces()).toEqual({ names: ["acme", "other"], renamed: new Map() });
		for (const [renamed, expected] of [
			[{ default: "acme", bad: 3 }, [["default", "acme"]]],
			["text", []],
			[null, []],
		] as const) {
			vi.stubGlobal(
				"fetch",
				vi.fn(async () => new Response(JSON.stringify({ workspaces: ["acme"], renamed }))),
			);
			expect(await readWorkspaces()).toEqual({ names: ["acme"], renamed: new Map(expected) });
		}
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response("no", { status: 500 })),
		);
		expect(await readWorkspaces()).toBeNull();
	});

	it("reads the workspace and the base path from the address", () => {
		window.history.replaceState({}, "", "/ui/w/acme/tasks/1");
		expect(workspaceFromLocation()).toBe("acme");
		expect(basePath()).toBe("/ui/w/acme");
		window.history.replaceState({}, "", "/ui/tasks");
		expect(workspaceFromLocation()).toBeNull();
		expect(basePath()).toBe("/ui");
		window.history.replaceState({}, "", "/login");
		expect(basePath()).toBe("/ui");
		window.history.replaceState({}, "", "/ui/w/%E0/tasks");
		expect(workspaceFromLocation()).toBe("%E0");
		expect(currentWorkspace()).toBe("%E0");
	});

	it("leaves the sign-in and other workspace-free addresses alone", () => {
		for (const path of [
			"/ui/login",
			"/ui/invite/abc",
			"/ui/reset",
			"/ui/pair",
			"/ui/authorize",
			"/ui/device/extra",
		]) {
			expect(workspaceFreePath(path)).toBe(true);
		}
		for (const path of ["/ui", "/ui/tasks", "/ui/w/acme/tasks"]) {
			expect(workspaceFreePath(path)).toBe(false);
		}
	});

	it("sends a plain page to the last workspace, else default, else the first", async () => {
		const replace = vi.fn();
		const where = { pathname: "/ui/tasks", search: "?x=1", hash: "#h" };
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				if (String(input).includes("workspaces")) {
					return new Response(JSON.stringify({ workspaces: ["acme", "other"] }));
				}
				return new Response(JSON.stringify({ workspace: { name: "other" } }));
			}),
		);
		expect(await routeToWorkspace({ location: where, replace })).toBe(false);
		expect(replace).toHaveBeenCalledWith("/ui/w/other/tasks?x=1#h");

		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				if (String(input).includes("workspaces")) {
					return new Response(JSON.stringify({ workspaces: ["acme", "default"] }));
				}
				return new Response(JSON.stringify({ workspace: { name: "gone" } }));
			}),
		);
		await routeToWorkspace({ location: where, replace });
		expect(replace).toHaveBeenLastCalledWith("/ui/w/default/tasks?x=1#h");

		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				if (String(input).includes("workspaces")) {
					return new Response(JSON.stringify({ workspaces: ["acme"] }));
				}
				return new Response(JSON.stringify({ workspace: "bad" }));
			}),
		);
		await routeToWorkspace({ location: where, replace });
		expect(replace).toHaveBeenLastCalledWith("/ui/w/acme/tasks?x=1#h");
	});

	it("opens a renamed workspace by the name it has now", async () => {
		const replace = vi.fn();
		const where = { pathname: "/ui/tasks", search: "", hash: "" };
		const names = ["aaa", "home", "personal"];
		const renamed = { default: "personal", house: "home" };
		for (const [last, expected] of [
			["house", "home"],
			["default", "personal"],
			["gone", "personal"],
		]) {
			vi.stubGlobal(
				"fetch",
				vi.fn(async (input: RequestInfo | URL) =>
					String(input).includes("workspaces")
						? new Response(JSON.stringify({ workspaces: names, renamed }))
						: new Response(JSON.stringify({ workspace: { name: last } })),
				),
			);
			await routeToWorkspace({ location: where, replace });
			expect(replace).toHaveBeenLastCalledWith(`/ui/w/${expected}/tasks`);
		}
	});

	it("names the same page in another workspace, with its query and hash", () => {
		window.history.replaceState({}, "", "/ui/w/acme/p/orch/board?project=x#26.1");
		expect(samePageIn("other")).toBe("/ui/w/other/p/orch/board?project=x#26.1");
		window.history.replaceState({}, "", "/ui/w/acme");
		expect(samePageIn("other")).toBe("/ui/w/other/");
		window.history.replaceState({}, "", "/ui/tasks");
		expect(samePageIn("other")).toBe("/ui/w/other/tasks");
	});

	it("draws the page as it is when the workspace list cannot be read", async () => {
		const replace = vi.fn();
		const where = { pathname: "/ui", search: "", hash: "" };
		for (const answer of [
			() => new Response("no", { status: 500 }),
			() => new Response(JSON.stringify({ workspaces: [] })),
			() => new Response(JSON.stringify({})),
			() => {
				throw new Error("offline");
			},
		]) {
			vi.stubGlobal(
				"fetch",
				vi.fn(async () => answer()),
			);
			expect(await routeToWorkspace({ location: where, replace })).toBe(true);
		}
		expect(replace).not.toHaveBeenCalled();
	});

	it("keeps the plain address for workspace-free pages and addresses already in a workspace", async () => {
		const replace = vi.fn();
		const fetch = vi.fn();
		vi.stubGlobal("fetch", fetch);
		for (const pathname of ["/ui/w/acme/tasks", "/other", "/ui/login", "/ui/pair"]) {
			expect(
				await routeToWorkspace({ location: { pathname, search: "", hash: "" }, replace }),
			).toBe(true);
		}
		expect(fetch).not.toHaveBeenCalled();
		expect(replace).not.toHaveBeenCalled();
	});

	it("draws the page after two seconds at the latest when the list hangs", async () => {
		const replace = vi.fn();
		vi.stubGlobal(
			"fetch",
			vi.fn(() => new Promise<Response>(() => {})),
		);
		expect(
			await routeToWorkspace({
				location: { pathname: "/ui", search: "", hash: "" },
				replace,
				timeoutMs: 5,
			}),
		).toBe(true);
		expect(replace).not.toHaveBeenCalled();
	});

	it("still chooses when the remembered workspace cannot be read", async () => {
		const replace = vi.fn();
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				if (String(input).includes("workspaces")) {
					return new Response(JSON.stringify({ workspaces: ["acme"] }));
				}
				return new Response("no", { status: 500 });
			}),
		);
		await routeToWorkspace({ location: { pathname: "/ui/", search: "", hash: "" }, replace });
		expect(replace).toHaveBeenCalledWith("/ui/w/acme/");
	});

	it("leaves a default workspace's requests untouched and handles every input kind", async () => {
		const fetch = vi.fn(
			async (_input: RequestInfo | URL, _init?: RequestInit) => new Response("{}"),
		);
		vi.stubGlobal("fetch", fetch);
		await workspaceFetch("/session");
		expect(fetch.mock.calls[0]?.[1]).toBeUndefined();
		setCurrentWorkspace("acme");
		await workspaceFetch(new Request("http://localhost/session"));
		await workspaceFetch(new URL("http://localhost/session"));
		await workspaceFetch("http://[");
		expect(fetch).toHaveBeenCalledTimes(4);
	});
});
