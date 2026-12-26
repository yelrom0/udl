import { afterEach, describe, expect, it } from "vitest";
import {
	cameFrom,
	clearVisited,
	lastAddress,
	normalizePath,
	recordNavigation,
	recordVisit,
	rememberTitle,
	visitedPages,
} from "./visited";

afterEach(() => {
	sessionStorage.clear();
	window.history.replaceState(null, "", "/ui/");
});

describe("visited pages (45.14)", () => {
	it("normalizes paths under /ui and a workspace, keeping a query out", () => {
		expect(normalizePath("/ui/w/team-a/p/orch/board?project=udl")).toBe("/p/orch/board");
		expect(normalizePath("/ui/p/orch/tasks/1.1")).toBe("/p/orch/tasks/1.1");
		expect(normalizePath("/ui/")).toBe("/");
		expect(normalizePath("accounts/")).toBe("/accounts");
	});

	it("keeps one entry per path, newest last, and the last address of each", () => {
		recordVisit({ path: "/settings", address: "/ui/settings", title: "Settings" });
		recordVisit({ path: "/accounts", address: "/ui/accounts?x=1", title: "Accounts" });
		recordVisit({ path: "/settings", address: "/ui/settings?tab=2", title: "Settings" });
		expect(visitedPages().map((one) => one.path)).toEqual(["/accounts", "/settings"]);
		expect(lastAddress("/settings")).toBe("/ui/settings?tab=2");
		expect(lastAddress("/accounts")).toBe("/ui/accounts?x=1");
		expect(lastAddress("/nope")).toBeNull();
	});

	it("keeps at most 30 pages", () => {
		for (let index = 0; index < 35; index += 1) {
			recordVisit({
				path: `/p/orch/tasks/${index}`,
				address: `/ui/p/orch/tasks/${index}`,
				title: `T${index}`,
			});
		}
		const kept = visitedPages();
		expect(kept).toHaveLength(30);
		expect(kept[0]?.path).toBe("/p/orch/tasks/5");
		expect(kept[29]?.path).toBe("/p/orch/tasks/34");
	});

	it("never keeps signing-in pages, nor an address with a code, token or state", () => {
		recordVisit({ path: "/login", address: "/ui/login", title: "Sign in" });
		recordVisit({ path: "/authorize", address: "/ui/authorize", title: "Authorize" });
		recordVisit({ path: "/accounts", address: "/ui/accounts?code=abc", title: "Accounts" });
		recordVisit({ path: "/accounts", address: "/ui/accounts?TOKEN=abc", title: "Accounts" });
		recordVisit({ path: "/accounts", address: "/ui/accounts?state=abc", title: "Accounts" });
		expect(visitedPages()).toEqual([]);
	});

	it("gives the page before, and none on a first page", () => {
		window.history.replaceState(null, "", "/ui/settings");
		expect(cameFrom()).toBeNull();
		recordVisit({ path: "/settings", address: "/ui/settings", title: "Settings" });
		recordVisit({ path: "/accounts", address: "/ui/accounts", title: "Accounts" });
		window.history.replaceState(null, "", "/ui/accounts");
		expect(cameFrom()?.path).toBe("/settings");
		expect(cameFrom()?.title).toBe("Settings");
		window.history.replaceState(null, "", "/ui/settings");
		expect(cameFrom()?.path).toBe("/accounts");
	});

	it("remembers the title of the page being drawn", () => {
		window.history.replaceState(null, "", "/ui/p/orch/merge");
		recordVisit({ path: "/p/orch/merge", address: "/ui/p/orch/merge", title: "" });
		rememberTitle("Ready to merge");
		expect(visitedPages()[0]?.title).toBe("Ready to merge");
	});

	it("records a plugin navigation with the page's base", () => {
		window.history.replaceState(null, "", "/ui/w/team-a/p/orch/inbox");
		recordNavigation("/p/orch/merge?project=udl");
		expect(lastAddress("/p/orch/merge")).toBe("/ui/w/team-a/p/orch/merge?project=udl");
	});

	it("clears on signing out", () => {
		recordVisit({ path: "/settings", address: "/ui/settings", title: "Settings" });
		clearVisited();
		expect(visitedPages()).toEqual([]);
	});
});
