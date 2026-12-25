import { afterEach, describe, expect, it, vi } from "vitest";
import {
	basePath,
	currentWorkspace,
	setCurrentWorkspace,
	WORKSPACE_HEADER,
	withWorkspaceQuery,
	workspaceFetch,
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
