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

	it("counts a list that cannot be read as empty and still works", async () => {
		const fetch = vi.fn(() => Promise.resolve(answer(500, { message: "no" })));
		vi.stubGlobal("fetch", fetch);

		await expect(preferences.getState().load()).resolves.toBeUndefined();
		await preferences.getState().load();

		expect(fetch).toHaveBeenCalledTimes(1);
		expect(preferences.getState().values).toEqual({});
		expect(preferences.getState().loaded).toBe(true);
		expect(preferences.getState().error).toBeNull();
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
