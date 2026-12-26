import { cleanup, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { recordVisit } from "../stores/visited";
import { ShellBreadcrumbs } from "./ShellBreadcrumbs";

afterEach(() => {
	cleanup();
	sessionStorage.clear();
	window.history.replaceState(null, "", "/ui/");
});

describe("ShellBreadcrumbs", () => {
	it("draws Settings › Accounts under the workspace's address, with no arrow when Settings is the way back", () => {
		window.history.replaceState(null, "", "/ui/w/team-a/accounts");
		recordVisit({ path: "/settings", address: "/ui/w/team-a/settings", title: "Settings" });
		recordVisit({ path: "/accounts", address: "/ui/w/team-a/accounts", title: "Accounts" });
		render(<ShellBreadcrumbs path="/accounts" />);
		const links = screen.getAllByRole("link");
		expect(links.map((one) => one.textContent)).toEqual(["Settings"]);
		expect(links[0]?.getAttribute("href")).toBe("/ui/w/team-a/settings");
		expect(screen.getByText("Accounts").getAttribute("aria-current")).toBe("page");
	});

	it("shows the way back when the page before is not on the trail", () => {
		window.history.replaceState(null, "", "/ui/w/team-a/accounts");
		recordVisit({ path: "/", address: "/ui/w/team-a/", title: "Dashboard" });
		recordVisit({ path: "/accounts", address: "/ui/w/team-a/accounts", title: "Accounts" });
		render(<ShellBreadcrumbs path="/accounts" />);
		expect(screen.getByRole("link", { name: "← Dashboard" }).getAttribute("href")).toBe(
			"/ui/w/team-a/",
		);
	});

	it("uses the last address this tab had for a crumb's path", () => {
		window.history.replaceState(null, "", "/ui/w/team-a/accounts");
		recordVisit({
			path: "/settings",
			address: "/ui/w/team-a/settings?tab=2",
			title: "Settings",
		});
		recordVisit({ path: "/accounts", address: "/ui/w/team-a/accounts", title: "Accounts" });
		render(<ShellBreadcrumbs path="/accounts" />);
		expect(screen.getByRole("link", { name: "Settings" }).getAttribute("href")).toBe(
			"/ui/w/team-a/settings?tab=2",
		);
	});

	it("names another workspace's page before as Board (a)", () => {
		window.history.replaceState(null, "", "/ui/w/b/accounts");
		recordVisit({
			path: "/ui/w/a/p/orch/board",
			address: "/ui/w/a/p/orch/board?project=udl",
			title: "Board",
		});
		recordVisit({ path: "/ui/w/b/accounts", address: "/ui/w/b/accounts", title: "Accounts" });
		render(<ShellBreadcrumbs path="/accounts" />);
		expect(screen.getByRole("link", { name: "← Board (a)" }).getAttribute("href")).toBe(
			"/ui/w/a/p/orch/board?project=udl",
		);
	});

	it("draws nothing on a top-level page or outside the shell's own routes", () => {
		const { container } = render(<ShellBreadcrumbs path="/settings" />);
		expect(container.innerHTML).toBe("");
		const other = render(<ShellBreadcrumbs path="/p/orch/inbox" />);
		expect(other.container.innerHTML).toBe("");
	});
});
