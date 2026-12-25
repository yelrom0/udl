import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ACCOUNT_PAGE, settingsPages, visiblePages } from "../people/nav";
import { ownNav } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import { SettingsNav } from "./SettingsNav";

const HUB_SETTINGS: readonly NavEntry[] = [
	{
		plugin: { name: "hub-members", version: "", baseUrl: "/ui/" },
		title: "Members",
		to: "/p/hub-members/",
		area: "people",
		section: "settings",
	},
	{
		plugin: { name: "hub-invitations", version: "", baseUrl: "/ui/" },
		title: "Invitations",
		to: "/p/hub-invitations/",
		area: "people",
		needs: "admin",
		section: "settings",
	},
	{
		plugin: { name: "hub-tokens", version: "", baseUrl: "/ui/" },
		title: "Tokens",
		to: "/p/hub-tokens/",
		area: null,
		section: "settings",
	},
	{
		plugin: { name: "hub-admin", version: "", baseUrl: "/ui/" },
		title: "Hub",
		to: "/p/hub-admin/",
		area: "hub",
		needs: "admin",
		section: "settings",
	},
];

const ALL = [...ownNav(), ...HUB_SETTINGS];

function draw(pages: readonly NavEntry[], path: string): void {
	const rootRoute = createRootRoute({ component: () => <SettingsNav pages={pages} /> });
	const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: "/" });
	const catchAll = createRoute({ getParentRoute: () => rootRoute, path: "$" });
	const router = createRouter({
		routeTree: rootRoute.addChildren([indexRoute, catchAll]),
		history: createMemoryHistory({ initialEntries: [path] }),
	});
	render(<RouterProvider router={router} />);
}

describe("the Settings list", () => {
	it("shows the groups in order, with the pages each holds", async () => {
		draw(settingsPages(visiblePages(ALL, [], true, true, [])), "/settings");
		const [nav] = await screen.findAllByRole("navigation", { name: "Settings" });
		if (nav === undefined) {
			throw new Error("no Settings navigation");
		}
		const headings = within(nav)
			.getAllByRole("heading", { level: 2 })
			.map((heading) => heading.textContent);
		expect(headings).toEqual(["You", "People", "Connections", "udl"]);
		const links = within(nav)
			.getAllByRole("link")
			.map((link) => link.textContent);
		expect(links).toEqual([
			"Account",
			"Tokens",
			"Members",
			"Invitations",
			"Accounts",
			"Plugins",
			"Databases",
			"Hub",
			"General",
		]);
	});

	it("leaves out a group with no page this person may open", async () => {
		const guest = visiblePages(ALL, [], false, true, []);
		draw(settingsPages(guest), "/account");
		const [nav] = await screen.findAllByRole("navigation", { name: "Settings" });
		if (nav === undefined) {
			throw new Error("no Settings navigation");
		}
		expect(
			within(nav)
				.getAllByRole("heading", { level: 2 })
				.map((heading) => heading.textContent),
		).toEqual(["You"]);
		expect(
			within(nav)
				.getAllByRole("link")
				.map((link) => link.textContent),
		).toEqual(["Account", "Tokens"]);
	});

	it("marks the page it is on active, including a page below one of the list", async () => {
		const all = settingsPages(visiblePages(ALL, [], true, true, []));
		draw(all, "/p/hub-members/invite");
		const [nav] = await screen.findAllByRole("navigation", { name: "Settings" });
		if (nav === undefined) {
			throw new Error("no Settings navigation");
		}
		const members = within(nav).getByRole("link", { name: "Members" });
		expect(members.className).toContain("menu-active");
		expect(within(nav).getByRole("link", { name: "Tokens" }).className).not.toContain(
			"menu-active",
		);
	});

	it("keeps the account page for a person and never for the key", () => {
		expect(ACCOUNT_PAGE.section).toBe("settings");
		expect(
			settingsPages(visiblePages(ALL, [], false, false, [])).map((page) => page.to),
		).not.toContain("/account");
	});

	it("is a closed details on a phone whose summary says where one is, opening on a click", async () => {
		const all = settingsPages(visiblePages(ALL, [], true, true, []));
		draw(all, "/p/hub-members/");

		const summary = await screen.findByText("Settings: Members");
		expect(summary.tagName).toBe("SUMMARY");
		const details = summary.closest("details");
		expect(details).not.toBeNull();
		const phoneNav = summary.closest("nav");
		expect(phoneNav).not.toBeNull();
		expect(phoneNav?.getAttribute("aria-label")).toBe("Settings");
		expect(details?.open).toBe(false);
		expect(within(details as HTMLElement).getByRole("link", { name: "Tokens" })).toBeTruthy();

		fireEvent.click(summary);
		expect(details?.open).toBe(true);

		fireEvent.click(within(details as HTMLElement).getByRole("link", { name: "Plugins" }));
		await waitFor(() => expect(screen.getByText("Settings: Plugins")).toBeTruthy());
		expect(screen.getByText("Settings: Plugins").closest("details")?.open).toBe(false);
	});
});
