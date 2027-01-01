/** The shell puts the signed-in person's typing mode on the page (45.47), for every text box. */

import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { preferences } from "./preferences";
import { chooseTyping, followTyping } from "./typing";

const shown = (): string | null => document.documentElement.getAttribute("data-typing");

/** What udl was sent, and its answer. */
function udl(status = 200): { method: string; path: string; body: unknown }[] {
	const calls: { method: string; path: string; body: unknown }[] = [];
	vi.stubGlobal(
		"fetch",
		vi.fn(async (path: string, init?: RequestInit) => {
			calls.push({
				method: init?.method ?? "GET",
				path,
				body: typeof init?.body === "string" ? JSON.parse(init.body) : undefined,
			});
			return new Response(JSON.stringify(status === 200 ? {} : { message: "no" }), { status });
		}),
	);
	return calls;
}

let stop: () => void = () => {};

beforeEach(() => {
	preferences.getState().clear();
	stop = followTyping();
});

afterEach(() => {
	stop();
	preferences.getState().clear();
	document.documentElement.removeAttribute("data-typing");
	vi.unstubAllGlobals();
});

describe("the typing mode on the page", () => {
	it("is the person's once their preferences are read, and gone when they sign out", () => {
		expect(shown()).toBeNull();
		preferences.setState({ values: { typing: { mode: "vim" } }, loaded: true });
		expect(shown()).toBe("vim");
		preferences.getState().clear();
		expect(shown()).toBeNull();
	});

	it("is already there when the shell starts following late", () => {
		stop();
		preferences.setState({ values: { typing: { mode: "emacs" } }, loaded: true });
		expect(shown()).toBeNull();
		stop = followTyping();
		expect(shown()).toBe("emacs");
	});

	it("stays as it is when another preference changes", () => {
		preferences.setState({ values: { typing: { mode: "vim" } }, loaded: true });
		preferences.setState({ values: { typing: { mode: "vim" }, start_page: { to: "/events" } } });
		expect(shown()).toBe("vim");
	});
});

describe("choosing a typing mode", () => {
	it("keeps it in udl, and forgets it for Normal", async () => {
		const calls = udl();
		await chooseTyping("vim");
		expect(shown()).toBe("vim");
		await chooseTyping("normal");
		expect(shown()).toBeNull();
		expect(calls).toEqual([
			{ method: "PUT", path: "/session/preferences/typing", body: { value: { mode: "vim" } } },
			{ method: "DELETE", path: "/session/preferences/typing", body: undefined },
		]);
	});

	it("goes back when udl refuses it", async () => {
		udl(500);
		await chooseTyping("vim");
		expect(shown()).toBeNull();
	});
});

describe("another tab of the same browser", () => {
	let tab: BroadcastChannel;

	// (Opened for each test: a tab hears nothing of what was said before it was there.)
	beforeEach(() => {
		tab = new BroadcastChannel("udl.typing");
	});

	afterEach(() => tab.close());

	it("hears of a choice that was kept, and only then", async () => {
		const heard: unknown[] = [];
		tab.onmessage = (event) => heard.push(event.data);
		udl(500);
		await chooseTyping("emacs");
		udl();
		await chooseTyping("vim");
		await vi.waitFor(() => expect(heard).toEqual([{ mode: "vim" }]));
	});

	it("is followed at once, by a page that is signed in", async () => {
		preferences.setState({ values: { start_page: { to: "/events" } }, loaded: true });
		tab.postMessage({ mode: "vim" });
		await vi.waitFor(() => expect(shown()).toBe("vim"));
		expect(preferences.getState().values.start_page).toEqual({ to: "/events" });
		tab.postMessage({ mode: "normal" });
		await vi.waitFor(() => expect(shown()).toBeNull());
		expect(preferences.getState().values.typing).toBeUndefined();
	});

	it("isn't followed by a page that is signed out", async () => {
		tab.postMessage({ mode: "vim" });
		await new Promise((done) => setTimeout(done, 50));
		expect(shown()).toBeNull();
	});
});
