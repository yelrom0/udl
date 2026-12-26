/**
 * Where a plugin's `ctx.navigate` goes: the shell's router once the page has one, and the
 * browser's own history before that (a page that is still starting up).
 */

import { describe, expect, it, vi } from "vitest";
import { anchorClicks, navigate, onNavigate, routerNavigation } from "./navigation";

describe("a plugin's navigation", () => {
	it("goes through the browser's own history before the page says otherwise", () => {
		const assign = vi.fn();
		vi.spyOn(window, "location", "get").mockReturnValue({
			...window.location,
			assign,
		} as Location);

		navigate("/p/gmail/inbox");

		expect(assign).toHaveBeenCalledWith("/p/gmail/inbox");
		vi.restoreAllMocks();
	});

	it("goes where the page's router says once it is told", () => {
		const go = vi.fn();
		onNavigate(go);

		navigate("/p/gmail/inbox");

		expect(go).toHaveBeenCalledWith("/p/gmail/inbox");
	});

	it("puts the page's base in front of the path, so the router moves and the server is not asked", () => {
		const pushed: string[] = [];
		const go = routerNavigation({ push: (path: string) => pushed.push(path) }, "/ui");

		go("/sites");
		go("p/gmail/inbox");

		expect(pushed).toEqual(["/ui/sites", "/ui/p/gmail/inbox"]);
	});

	it("moves the router on a same-origin link, also inside a shadow root, and leaves others", () => {
		const pushed: string[] = [];
		anchorClicks({ push: (path: string) => pushed.push(path) }, "/ui");
		const host = document.createElement("div");
		const root = host.attachShadow({ mode: "open" });
		const inside = document.createElement("a");
		inside.href = "/ui/p/orch/tasks/29.2?x=1";
		root.append(inside);
		document.body.append(host);
		inside.dispatchEvent(
			new MouseEvent("click", { bubbles: true, composed: true, cancelable: true }),
		);
		expect(pushed).toEqual(["/ui/p/orch/tasks/29.2?x=1"]);

		const otherWorkspace = document.createElement("a");
		otherWorkspace.href = "/ui/w/two/p/orch/board";
		document.body.append(otherWorkspace);
		otherWorkspace.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
		expect(pushed).toHaveLength(1);

		const outside = document.createElement("a");
		outside.href = "https://example.com/elsewhere";
		document.body.append(outside);
		outside.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
		expect(pushed).toHaveLength(1);

		const blank = document.createElement("a");
		blank.href = "/ui/p/orch/board";
		blank.target = "_blank";
		document.body.append(blank);
		blank.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
		expect(pushed).toHaveLength(1);
		host.remove();
		otherWorkspace.remove();
		outside.remove();
		blank.remove();
	});

	it("leaves a link to another workspace to the browser under a workspace base", () => {
		const pushed: string[] = [];
		anchorClicks({ push: (path: string) => pushed.push(path) }, "/ui/w/one");
		const other = document.createElement("a");
		other.href = "/ui/w/two/p/orch/board";
		document.body.append(other);
		other.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
		expect(pushed).toEqual([]);

		const own = document.createElement("a");
		own.href = "/ui/w/one/p/orch/board";
		document.body.append(own);
		own.dispatchEvent(new MouseEvent("click", { bubbles: true, cancelable: true }));
		expect(pushed).toEqual(["/ui/w/one/p/orch/board"]);
		other.remove();
		own.remove();
	});
});
