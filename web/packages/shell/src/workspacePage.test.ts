import { describe, expect, it, vi } from "vitest";
import { WORKSPACE_HEADER } from "./workspace";
import { destinationInWorkspace } from "./workspacePage";

function lists(plugins: unknown[], generated: unknown[]): typeof globalThis.fetch {
	return vi.fn(async (input: RequestInfo | URL, _init?: RequestInit) => {
		const url = String(input);
		if (url.includes("plugins.json")) {
			return new Response(JSON.stringify({ plugins, problems: [] }), { status: 200 });
		}
		return new Response(JSON.stringify({ plugins: generated }), { status: 200 });
	});
}

const manifest = (name: string, routes: string[]) => ({
	name,
	contributes: { routes },
});

describe("where a workspace change goes", () => {
	it("keeps the shell's own pages and drops panels to the start page", async () => {
		expect(await destinationInWorkspace("other", "/")).toBe("/");
		expect(await destinationInWorkspace("other", "/accounts")).toBe("/accounts");
		expect(await destinationInWorkspace("other", "/panel/orch/chat")).toBe("/");
	});

	it("keeps a plugin page that the new workspace has, with the new workspace header", async () => {
		const fetch = lists([manifest("orch", ["board", "tasks/$key"])], []);
		expect(await destinationInWorkspace("other", "/p/orch/board", { fetch })).toBe("/p/orch/board");
		const calls = (fetch as ReturnType<typeof vi.fn>).mock.calls;
		const init = calls[0]?.[1] as RequestInit | undefined;
		expect(new Headers(init?.headers).get(WORKSPACE_HEADER)).toBe("other");
	});

	it("goes to the start page for one thing's page, a missing plugin or an unreadable list", async () => {
		expect(
			await destinationInWorkspace("other", "/p/orch/tasks/1.1", {
				fetch: lists([manifest("orch", ["board", "tasks/$key"])], []),
			}),
		).toBe("/");
		expect(await destinationInWorkspace("other", "/p/orch/board", { fetch: lists([], []) })).toBe(
			"/",
		);
		expect(
			await destinationInWorkspace("other", "/p/orch/board", {
				fetch: vi.fn(async () => new Response("no", { status: 500 })),
			}),
		).toBe("/");
	});

	it("keeps a generated plugin's page", async () => {
		expect(
			await destinationInWorkspace("other", "/p/notes/list", {
				fetch: lists([], [{ name: "notes" }]),
			}),
		).toBe("/p/notes/list");
	});

	it("gives up to the start page when the lists do not answer within the limit", async () => {
		const fetch = vi.fn(() => new Promise<Response>(() => {}));
		expect(await destinationInWorkspace("other", "/p/orch/board", { fetch, timeoutMs: 5 })).toBe(
			"/",
		);
	});
});
