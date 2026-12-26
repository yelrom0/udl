import { afterEach, describe, expect, it } from "vitest";
import { setPerson } from "./person";
import {
	cameFrom,
	clearVisited,
	lastAddress,
	normalizePath,
	recordNavigation,
	recordVisit,
	rememberTitle,
	visitedPages,
	wayBack,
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

	it("never keeps signing-in pages, nor an address with a code, token, access_token or id_token in query or hash", () => {
		recordVisit({ path: "/login", address: "/ui/login", title: "Sign in" });
		recordVisit({ path: "/authorize", address: "/ui/authorize", title: "Authorize" });
		recordVisit({
			path: "/another-device",
			address: "/ui/another-device#abc",
			title: "Sign in another device",
		});
		recordVisit({ path: "/accounts", address: "/ui/accounts?code=abc", title: "Accounts" });
		recordVisit({ path: "/accounts", address: "/ui/accounts?TOKEN=abc", title: "Accounts" });
		recordVisit({ path: "/accounts", address: "/ui/accounts?access_token=abc", title: "Accounts" });
		recordVisit({ path: "/accounts", address: "/ui/accounts#id_token=abc", title: "Accounts" });
		recordVisit({ path: "/accounts", address: "/ui/accounts?state=abc&code=1", title: "Accounts" });
		recordVisit({
			path: "/accounts",
			address: "/ui/accounts?state=abc&error=x",
			title: "Accounts",
		});
		recordVisit({ path: "/accounts", address: "/ui/accounts#state=abc&code=1", title: "Accounts" });
		expect(visitedPages()).toEqual([]);
	});

	it("keeps a state filter on its own (the board's ?state=open)", () => {
		recordVisit({
			path: "/p/orch/board",
			address: "/ui/p/orch/board?project=udl&state=open",
			title: "Board",
		});
		expect(visitedPages()[0]?.address).toBe("/ui/p/orch/board?project=udl&state=open");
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

	it("keeps entries by workspace and path, and answers only for the open workspace", () => {
		window.history.replaceState(null, "", "/ui/w/a/p/orch/board?state=open");
		recordVisit({
			path: "/ui/w/a/p/orch/board",
			address: "/ui/w/a/p/orch/board?state=open",
			title: "Board",
		});
		window.history.replaceState(null, "", "/ui/w/b/");
		expect(lastAddress("/p/orch/board")).toBeNull();
		recordVisit({
			path: "/ui/w/b/p/orch/board",
			address: "/ui/w/b/p/orch/board",
			title: "Board",
		});
		expect(lastAddress("/p/orch/board")).toBe("/ui/w/b/p/orch/board");
		expect(visitedPages().map((one) => [one.workspace, one.path])).toEqual([
			["a", "/p/orch/board"],
			["b", "/p/orch/board"],
		]);
	});

	it("names another workspace's page before as Board (a), not on the trail", () => {
		window.history.replaceState(null, "", "/ui/w/a/p/orch/board");
		recordVisit({
			path: "/ui/w/a/p/orch/board",
			address: "/ui/w/a/p/orch/board?project=udl",
			title: "Board",
		});
		window.history.replaceState(null, "", "/ui/w/b/p/orch/tasks/1.1");
		recordVisit({
			path: "/ui/w/b/p/orch/tasks/1.1",
			address: "/ui/w/b/p/orch/tasks/1.1",
			title: "Task 1.1",
		});
		expect(wayBack([{ label: "Board", href: "/ui/w/b/p/orch/board" }])).toEqual({
			label: "Board (a)",
			href: "/ui/w/a/p/orch/board?project=udl",
		});
	});

	it("keeps a title remembered before its visit, and says Back when there is no title", () => {
		window.history.replaceState(null, "", "/ui/p/orch/merge");
		rememberTitle("Ready to merge");
		recordVisit({ path: "/ui/p/orch/merge", address: "/ui/p/orch/merge", title: "" });
		expect(visitedPages()[0]?.title).toBe("Ready to merge");
		clearVisited();
		window.history.replaceState(null, "", "/ui/settings");
		recordVisit({ path: "/ui/settings", address: "/ui/settings", title: "" });
		window.history.replaceState(null, "", "/ui/p/orch/tasks/1.1");
		recordVisit({ path: "/ui/p/orch/tasks/1.1", address: "/ui/p/orch/tasks/1.1", title: "" });
		expect(wayBack([])).toEqual({ label: "Back", href: "/ui/settings" });
	});

	it("empties when another person signs in in the same tab", () => {
		setPerson("alice");
		recordVisit({ path: "/settings", address: "/ui/settings", title: "Settings" });
		expect(visitedPages()).toHaveLength(1);
		setPerson("bob");
		expect(visitedPages()).toEqual([]);
		setPerson(null);
	});
});
