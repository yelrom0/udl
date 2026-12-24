import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { preferences, usePreferences } from "./preferences";
import { session, signOut } from "./session";

function answer(status: number, body: unknown = null): Response {
	return new Response(body === null ? null : JSON.stringify(body), {
		status,
		headers: body === null ? {} : { "Content-Type": "application/json" },
	});
}

function pathOf(input: RequestInfo | URL): string {
	const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
	return new URL(url, "http://localhost").pathname;
}

beforeEach(() => {
	preferences.getState().clear();
	session.setState({ state: "signed-in" });
});

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	preferences.getState().clear();
	session.setState({ state: "unknown" });
});

describe("the preferences store", () => {
	it("reads once after signing in", async () => {
		const fetch = vi.fn((input: RequestInfo | URL) => {
			expect(pathOf(input)).toBe("/session/preferences");
			return Promise.resolve(answer(200, { "menu.favourites": { entries: ["sites"] } }));
		});
		vi.stubGlobal("fetch", fetch);

		await Promise.all([preferences.getState().load(), preferences.getState().load()]);
		await preferences.getState().load();

		expect(fetch).toHaveBeenCalledTimes(1);
		expect(preferences.getState().values).toEqual({
			"menu.favourites": { entries: ["sites"] },
		});
		expect(preferences.getState().loaded).toBe(true);
	});

	it("keeps what was set and removed while the first read is still waiting", async () => {
		let finishLoad: (response: Response) => void = () => {};
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return Promise.resolve(answer(204));
			}
			if (init?.method === "DELETE") {
				return Promise.resolve(answer(204));
			}
			return new Promise<Response>((resolve) => {
				finishLoad = resolve;
			});
		});
		vi.stubGlobal("fetch", fetch);

		const loading = preferences.getState().load();
		const setting = preferences.getState().set("a", { new: true });
		const forgetting = preferences.getState().forget("b");
		finishLoad(answer(200, { a: { old: true }, b: { old: true }, c: { keep: true } }));
		await Promise.all([loading, setting, forgetting]);

		expect(preferences.getState().values).toEqual({ a: { new: true }, c: { keep: true } });
		expect(preferences.getState().loaded).toBe(true);
	});

	it("goes back to the server's value when a write during the first read fails", async () => {
		let finishLoad: (response: Response) => void = () => {};
		let finishWrite: (response: Response) => void = () => {};
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return new Promise<Response>((resolve) => {
					finishWrite = resolve;
				});
			}
			return new Promise<Response>((resolve) => {
				finishLoad = resolve;
			});
		});
		vi.stubGlobal("fetch", fetch);

		const loading = preferences.getState().load();
		const saving = preferences.getState().set("board", { view: "list" });
		finishLoad(answer(200, { board: { view: "columns" } }));
		await loading;
		expect(preferences.getState().values.board).toEqual({ view: "list" });

		finishWrite(answer(500, { message: "no" }));
		await expect(saving).resolves.toBe(false);

		expect(preferences.getState().values.board).toEqual({ view: "columns" });
	});

	it("shows a write at once, then goes back and says so when it fails", async () => {
		let finish: (response: Response) => void = () => {};
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return new Promise<Response>((resolve) => {
					finish = resolve;
				});
			}
			return Promise.resolve(answer(200, { board: { view: "columns" } }));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();

		const saving = preferences.getState().set("board", { view: "list" });
		expect(preferences.getState().values.board).toEqual({ view: "list" });
		const call = fetch.mock.calls.find(([, init]) => init?.method === "PUT");
		expect(call?.[0]).toBe("/session/preferences/board");
		expect(call?.[1]?.headers).toMatchObject({ "X-UDL-CSRF": "1" });

		finish(answer(500, { message: "udl failed; its log says why" }));
		await expect(saving).resolves.toBe(false);

		expect(preferences.getState().values.board).toEqual({ view: "columns" });
		expect(preferences.getState().error).toContain("udl failed");
	});

	it("takes a new key away again when its write fails", async () => {
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return Promise.resolve(answer(400, { detail: "A preference value is too big" }));
			}
			return Promise.resolve(answer(200, {}));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();

		await preferences.getState().set("big", { text: "x" });

		expect(preferences.getState().values).toEqual({});
		expect(preferences.getState().error).toBe("A preference value is too big");
	});

	it("empties when signing out", async () => {
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "DELETE") {
				return Promise.resolve(answer(204));
			}
			return Promise.resolve(answer(200, { board: { view: "columns" } }));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();
		expect(preferences.getState().values).not.toEqual({});

		await signOut();

		expect(preferences.getState().values).toEqual({});
		expect(preferences.getState().loaded).toBe(false);
	});

	it("counts a list that cannot be read as empty and tries again on the next page", async () => {
		let calls = 0;
		const fetch = vi.fn(() => {
			calls += 1;
			return Promise.resolve(
				calls === 1 ? answer(500, { message: "no" }) : answer(200, { board: { view: "columns" } }),
			);
		});
		vi.stubGlobal("fetch", fetch);

		await expect(preferences.getState().load()).resolves.toBeUndefined();
		expect(preferences.getState().values).toEqual({});
		expect(preferences.getState().loaded).toBe(false);
		expect(preferences.getState().error).toBeNull();

		await preferences.getState().load();
		expect(fetch).toHaveBeenCalledTimes(2);
		expect(preferences.getState().values).toEqual({ board: { view: "columns" } });
		expect(preferences.getState().loaded).toBe(true);
	});

	it("runs writes of one key one at a time and sends only the newest waiting value", async () => {
		const puts: Array<{ body: unknown; finish: (response: Response) => void }> = [];
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return new Promise<Response>((resolve) => {
					puts.push({
						body: JSON.parse(String(init.body)),
						finish: resolve,
					});
				});
			}
			return Promise.resolve(answer(200, { nav: { hidden: [] } }));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();

		const first = preferences.getState().set("nav", { hidden: ["a"] });
		expect(puts).toHaveLength(1);
		const second = preferences.getState().set("nav", { hidden: ["a", "b"] });
		const third = preferences.getState().set("nav", { hidden: ["a", "b", "c"] });
		expect(puts).toHaveLength(1);
		expect(preferences.getState().values.nav).toEqual({ hidden: ["a", "b", "c"] });

		puts[0]?.finish(answer(204));
		await expect(first).resolves.toBe(true);
		await expect(second).resolves.toBe(false);
		expect(puts).toHaveLength(2);
		expect(puts[1]?.body).toEqual({ value: { hidden: ["a", "b", "c"] } });

		puts[1]?.finish(answer(204));
		await expect(third).resolves.toBe(true);
		expect(preferences.getState().values.nav).toEqual({ hidden: ["a", "b", "c"] });
	});

	it("goes back to the last accepted value when a write fails, not before a waiting one", async () => {
		const puts: Array<{ finish: (response: Response) => void }> = [];
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return new Promise<Response>((resolve) => {
					puts.push({ finish: resolve });
				});
			}
			return Promise.resolve(answer(200, { nav: { hidden: ["old"] } }));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();

		const first = preferences.getState().set("nav", { hidden: ["one"] });
		const second = preferences.getState().set("nav", { hidden: ["two"] });
		puts[0]?.finish(answer(500, { message: "first failed" }));
		await expect(first).resolves.toBe(false);
		// The newer value is still on screen and goes next.
		expect(preferences.getState().values.nav).toEqual({ hidden: ["two"] });
		expect(puts).toHaveLength(2);

		puts[1]?.finish(answer(500, { message: "second failed" }));
		await expect(second).resolves.toBe(false);
		expect(preferences.getState().values.nav).toEqual({ hidden: ["old"] });
		expect(preferences.getState().error).toBe("second failed");
	});

	it("reverts to the accepted value after an earlier write succeeds and a later one fails", async () => {
		const puts: Array<{ finish: (response: Response) => void }> = [];
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return new Promise<Response>((resolve) => {
					puts.push({ finish: resolve });
				});
			}
			return Promise.resolve(answer(200, { nav: { hidden: [] } }));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();

		const first = preferences.getState().set("nav", { hidden: ["one"] });
		const second = preferences.getState().set("nav", { hidden: ["two"] });
		puts[0]?.finish(answer(204));
		await expect(first).resolves.toBe(true);
		expect(puts).toHaveLength(2);
		puts[1]?.finish(answer(500, { message: "second failed" }));
		await expect(second).resolves.toBe(false);
		expect(preferences.getState().values.nav).toEqual({ hidden: ["one"] });
		expect(preferences.getState().error).toBe("second failed");
	});

	it("drops writes that end after signing out and never sends a waiting value", async () => {
		let finishFirst: (response: Response) => void = () => {};
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return new Promise<Response>((resolve) => {
					finishFirst = resolve;
				});
			}
			return Promise.resolve(answer(200, { nav: { hidden: [] } }));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();

		const first = preferences.getState().set("nav", { hidden: ["one"] });
		const waiting = preferences.getState().set("nav", { hidden: ["two"] });
		preferences.getState().clear();
		await expect(waiting).resolves.toBe(false);
		finishFirst(answer(500, { message: "old person failed" }));
		await expect(first).resolves.toBe(false);
		expect(preferences.getState().values).toEqual({});
		expect(preferences.getState().error).toBeNull();
		expect(fetch.mock.calls.filter(([, init]) => init?.method === "PUT")).toHaveLength(1);
	});

	it("keeps a newer read when an older read ends after a clear", async () => {
		const reads: Array<(response: Response) => void> = [];
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === undefined) {
				return new Promise<Response>((resolve) => {
					reads.push(resolve);
				});
			}
			return Promise.resolve(answer(204));
		});
		vi.stubGlobal("fetch", fetch);

		const old = preferences.getState().load();
		preferences.getState().clear();
		const fresh = preferences.getState().load();
		expect(reads).toHaveLength(2);
		reads[1]?.(answer(200, { nav: { hidden: ["new"] } }));
		await fresh;
		reads[0]?.(answer(200, { nav: { hidden: ["old"] } }));
		await old;
		expect(preferences.getState().values).toEqual({ nav: { hidden: ["new"] } });
	});

	it("shows the error as an alert through the hook", async () => {
		const fetch = vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
			if (init?.method === "PUT") {
				return Promise.resolve(answer(500, { message: "nope" }));
			}
			return Promise.resolve(answer(200, {}));
		});
		vi.stubGlobal("fetch", fetch);
		await preferences.getState().load();
		await preferences.getState().set("a", { one: 1 });

		const { result } = renderHook(() => usePreferences((state) => state.error));
		expect(result.current).toBe("nope");
		preferences.getState().clearError();
		expect(preferences.getState().error).toBeNull();
	});
});
