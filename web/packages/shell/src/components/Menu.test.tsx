import {
	createMemoryHistory,
	createRootRoute,
	createRoute,
	createRouter,
	RouterProvider,
} from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ownNav } from "../plugins/own";
import type { NavEntry } from "../plugins/registry";
import { preferences } from "../stores/preferences";
import { Menu } from "./Menu";

function draw(
	path = "/ui/downloads",
	onNavigate = () => {},
	pages: readonly NavEntry[] = ownNav(),
	settingsActive = false,
): void {
	const rootRoute = createRootRoute({
		component: () => (
			<Menu
				pages={pages}
				path={path.replace(/^\/ui/, "") || "/"}
				settingsActive={settingsActive}
				onNavigate={onNavigate}
			/>
		),
	});
	const indexRoute = createRoute({ getParentRoute: () => rootRoute, path: "/" });
	const catchAll = createRoute({ getParentRoute: () => rootRoute, path: "$" });
	const router = createRouter({
		routeTree: rootRoute.addChildren([indexRoute, catchAll]),
		history: createMemoryHistory({ initialEntries: [path] }),
	});
	render(<RouterProvider router={router} />);
}

beforeEach(() => {
	preferences.getState().clear();
});

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	preferences.getState().clear();
});

describe("the main menu", () => {
	it("shows today's menu with an Edit menu button and no More when nothing is hidden", async () => {
		draw();
		expect(await screen.findByRole("link", { name: "Dashboard" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
		expect(screen.queryByRole("button", { name: "More" })).toBeNull();
		expect(screen.getByRole("button", { name: "Edit menu" })).toBeTruthy();
	});

	it("puts hidden entries behind More, sums their counts there, and opens More on a hidden page", async () => {
		preferences.setState({ values: { nav: { hidden: ["/chains", "/events"] } } });
		const pages = ownNav().map((page) =>
			page.to === "/chains"
				? { ...page, count: 2 }
				: page.to === "/events"
					? { ...page, count: 3 }
					: page,
		);
		draw("/ui/downloads", () => {}, pages);
		expect(await screen.findByRole("link", { name: "Dashboard" })).toBeTruthy();
		expect(screen.queryByRole("link", { name: /^Chains/ })).toBeNull();
		const more = screen.getByRole("button", { name: /More/ });
		expect(more.getAttribute("aria-expanded")).toBe("false");
		expect(within(more).getByTestId("nav-count").textContent).toBe("5 waiting");

		fireEvent.click(more);
		expect(more.getAttribute("aria-expanded")).toBe("true");
		expect(screen.getByRole("link", { name: /^Chains/ })).toBeTruthy();
		expect(screen.getByRole("link", { name: /^Events/ })).toBeTruthy();
	});

	it("opens More by itself while the page shown is one of its entries, and a click closes and opens it", async () => {
		preferences.setState({ values: { nav: { hidden: ["/chains"] } } });
		draw("/ui/chains");
		const more = await screen.findByRole("button", { name: /More/ });
		expect(more.getAttribute("aria-expanded")).toBe("true");
		expect(screen.getByRole("link", { name: "Chains" })).toBeTruthy();
		fireEvent.click(more);
		expect(more.getAttribute("aria-expanded")).toBe("false");
		expect(screen.queryByRole("link", { name: "Chains" })).toBeNull();
		fireEvent.click(more);
		expect(more.getAttribute("aria-expanded")).toBe("true");
	});

	it("keeps a hidden Settings entry under More and opens More on any settings page", async () => {
		preferences.setState({ values: { nav: { hidden: ["settings"] } } });
		draw("/ui/plugins", () => {}, ownNav(), true);
		expect(await screen.findByRole("link", { name: "Dashboard" })).toBeTruthy();
		const more = screen.getByRole("button", { name: /More/ });
		expect(more.getAttribute("aria-expanded")).toBe("true");
		expect(screen.getByRole("link", { name: "Settings" })).toBeTruthy();
		fireEvent.click(more);
		expect(more.getAttribute("aria-expanded")).toBe("false");
		expect(screen.queryByRole("link", { name: "Settings" })).toBeNull();
	});

	it("stars entries by keyboard, saves the hidden addresses, and never opens a page while editing", async () => {
		const calls: Array<{ method: string; body: unknown }> = [];
		vi.stubGlobal(
			"fetch",
			vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
				calls.push({
					method: init?.method ?? "GET",
					body: typeof init?.body === "string" ? JSON.parse(init.body) : null,
				});
				return Promise.resolve(new Response(null, { status: 204 }));
			}),
		);
		draw();
		const edit = await screen.findByRole("button", { name: "Edit menu" });
		edit.focus();
		fireEvent.click(edit);
		expect(document.activeElement).toBe(
			screen.getByRole("button", { name: "Dashboard in the menu" }),
		);

		const chains = screen.getByRole("button", { name: "Chains in the menu" });
		expect(chains.getAttribute("aria-pressed")).toBe("true");
		expect(screen.queryByRole("link", { name: "Chains" })).toBeNull();
		chains.focus();
		fireEvent.keyDown(chains, { key: "Enter" });
		fireEvent.click(chains);
		await waitFor(() =>
			expect(calls.at(-1)).toEqual({ method: "PUT", body: { value: { hidden: ["/chains"] } } }),
		);
		expect(
			screen.getByRole("button", { name: "Chains in the menu" }).getAttribute("aria-pressed"),
		).toBe("false");
		// (The entry's label is not a link while editing.)
		expect(screen.queryByRole("link", { name: /Chains/ })).toBeNull();
	});

	it("ends editing with Escape and Done, returning focus to Edit menu, and Show all turns every star on", async () => {
		const bodies: unknown[] = [];
		vi.stubGlobal(
			"fetch",
			vi.fn((_input: RequestInfo | URL, init?: RequestInit) => {
				if (typeof init?.body === "string") {
					bodies.push(JSON.parse(init.body));
				}
				return Promise.resolve(new Response(null, { status: 204 }));
			}),
		);
		preferences.setState({ values: { nav: { hidden: ["/chains", "/events"] } } });
		draw();
		fireEvent.click(await screen.findByRole("button", { name: "Edit menu" }));
		expect(
			screen.getByRole("button", { name: "Chains in the menu" }).getAttribute("aria-pressed"),
		).toBe("false");
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByRole("button", { name: "Chains in the menu" })).toBeNull();
		expect(document.activeElement).toBe(screen.getByRole("button", { name: "Edit menu" }));

		fireEvent.click(screen.getByRole("button", { name: "Edit menu" }));
		expect(document.activeElement).toBe(
			screen.getByRole("button", { name: "Dashboard in the menu" }),
		);
		fireEvent.click(screen.getByRole("button", { name: "Show all" }));
		await waitFor(() => expect(bodies.at(-1)).toEqual({ value: { hidden: [] } }));
		for (const button of screen.getAllByRole("button", { name: / in the menu$/ })) {
			expect(button.getAttribute("aria-pressed")).toBe("true");
		}
		fireEvent.click(screen.getByRole("button", { name: "Done" }));
		expect(document.activeElement).toBe(screen.getByRole("button", { name: "Edit menu" }));
	});

	it("calls onNavigate when a link is chosen", async () => {
		const navigated = vi.fn();
		draw("/ui/downloads", navigated);
		fireEvent.click(await screen.findByRole("link", { name: "Dashboard" }));
		expect(navigated).toHaveBeenCalledTimes(1);
	});

	it("chooses a start page while editing the menu and saves it, with Automatic clearing it", async () => {
		const calls: Array<{ method: string; url: string; body: unknown }> = [];
		vi.stubGlobal(
			"fetch",
			vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
				const url =
					typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
				calls.push({
					method: init?.method ?? "GET",
					url,
					body: typeof init?.body === "string" ? JSON.parse(init.body) : null,
				});
				return Promise.resolve(new Response(null, { status: 204 }));
			}),
		);
		draw();
		fireEvent.click(await screen.findByRole("button", { name: "Edit menu" }));
		const select = screen.getByLabelText("Start page");
		expect(within(select).getByRole("option", { name: "Automatic" })).toBeTruthy();
		expect(within(select).getByRole("option", { name: "Events" })).toBeTruthy();
		expect(within(select).getByRole("option", { name: "General" })).toBeTruthy();
		fireEvent.change(select, { target: { value: "/events" } });
		await waitFor(() =>
			expect(calls.at(-1)).toEqual({
				method: "PUT",
				url: "/session/preferences/start_page",
				body: { value: { to: "/events" } },
			}),
		);
		expect((select as HTMLSelectElement).value).toBe("/events");
		fireEvent.change(select, { target: { value: "" } });
		await waitFor(() =>
			expect(calls.at(-1)).toEqual({
				method: "DELETE",
				url: "/session/preferences/start_page",
				body: null,
			}),
		);
	});

	it("shows Automatic for a saved start page that is no longer in the menu, keeping it saved", async () => {
		preferences.setState({ values: { start_page: { to: "/gone" } } });
		draw();
		fireEvent.click(await screen.findByRole("button", { name: "Edit menu" }));
		expect((screen.getByLabelText("Start page") as HTMLSelectElement).value).toBe("");
		expect(preferences.getState().values.start_page).toEqual({ to: "/gone" });
	});

	it("asks for a menu entry's page after 80 ms on it, once per five seconds, never on touch", async () => {
		const heard: string[] = [];
		const onAsk = (event: Event) => {
			heard.push((event as CustomEvent<{ to: string }>).detail.to);
		};
		window.addEventListener("udl:prefetch", onAsk);
		draw();
		const dashboard = await screen.findByRole("link", { name: "Dashboard" });
		fireEvent.pointerEnter(dashboard, { pointerType: "touch" });
		await new Promise((resolve) => setTimeout(resolve, 100));
		expect(heard).toEqual([]);
		fireEvent.pointerEnter(dashboard, { pointerType: "mouse" });
		await new Promise((resolve) => setTimeout(resolve, 100));
		expect(heard).toHaveLength(1);
		fireEvent.pointerLeave(dashboard);
		fireEvent.pointerEnter(dashboard, { pointerType: "mouse" });
		await new Promise((resolve) => setTimeout(resolve, 100));
		expect(heard).toHaveLength(1);
		window.removeEventListener("udl:prefetch", onAsk);
	});
});
