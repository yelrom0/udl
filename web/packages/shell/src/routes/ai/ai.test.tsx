import { createMemoryHistory, createRouter, RouterProvider } from "@tanstack/react-router";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { act } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { resetPeopleForTests } from "../../people/store";
import { publishChange } from "../../plugins/changes";
import { onNavigate, routerNavigation } from "../../plugins/navigation";
import { registerPlugins } from "../../plugins/shell";
import { BASE } from "../../router";
import { routeTree } from "../../routeTree.gen";
import { setGenerated } from "../../stores/generated";
import { clear } from "../../stores/live";
import { plugins, setPlugins, type UIPluginInfo } from "../../stores/plugins";
import { session } from "../../stores/session";
import { QuietEventSource, startFakingMatchMedia, stopFakingMatchMedia } from "../../test-setup";
import { modelPageHref } from "./index";

function answer(status: number, body: unknown): Response {
	return new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});
}

function pathOf(input: RequestInfo | URL): string {
	const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
	return new URL(url, "http://localhost").pathname;
}

const bundle = vi.hoisted(() => ({
	model: null as
		| ((
				target: HTMLElement,
				props: {
					provider: string;
					name: string;
					kind: string;
					project: string;
					onFilter: (next: { kind: string; project: string }) => void;
				},
				ctx: unknown,
		  ) => { update(props: unknown): void; unmount(): void })
		| null,
	models: null as
		| ((
				target: HTMLElement,
				props: { modelHref(provider: string, name: string): string },
				ctx: unknown,
		  ) => { update(props: unknown): void; unmount(): void })
		| null,
}));

vi.mock("../../plugins/load", () => ({
	forgetPlugins: () => {},
	loadPlugin: async () => ({
		aiModel: {
			activity: (target: HTMLElement, props: never, ctx: unknown) => {
				if (bundle.model === null) {
					throw new Error("the test gave no model page");
				}
				return bundle.model(target, props, ctx);
			},
		},
		aiModels: {
			inUse: (target: HTMLElement, props: never, ctx: unknown) => {
				if (bundle.models === null) {
					throw new Error("the test gave no in-use table");
				}
				return bundle.models(target, props, ctx);
			},
		},
	}),
}));

function udl(
	answers: (path: string) => Response | Promise<Response> | undefined,
	who: { people?: boolean; reads?: readonly string[] } = {},
): void {
	const people = who.people ?? false;
	vi.stubGlobal(
		"fetch",
		vi.fn((input: RequestInfo | URL) => {
			if (input === "/session") {
				return Promise.resolve(new Response(null, { status: 204 }));
			}
			const path = pathOf(input);
			if (path === "/auth/methods") {
				return Promise.resolve(answer(200, { people, oauth: false }));
			}
			if (path === "/auth/account" && people) {
				return Promise.resolve(
					answer(200, {
						user: {
							handle: "gina",
							display_name: "Gina",
							email: null,
							status: "active",
							hub_admin: false,
							default_workspace: "default",
						},
						memberships: [{ workspace: "default", role: "guest" }],
						reads: who.reads ?? [],
						manages: [],
						ai_setup: {
							available: true,
							text: "Connect a program.",
							address: "https://hub.example/w/default/mcp",
							workspace: "default",
							hub: true,
							check_operation: "get_me",
							programs: [],
						},
						passkeys: [],
						has_password: true,
						recovery_codes_left: 0,
						totp: { configured: false, confirmed: false },
						sessions: [],
						tokens: [],
						signed_in_with: "password",
					}),
				);
			}
			if (path === "/events") {
				return Promise.resolve(new Response(null, { status: 204 }));
			}
			return Promise.resolve(answers(path) ?? answer(200, {}));
		}),
	);
}

function calledPaths(): string[] {
	return vi
		.mocked(globalThis.fetch)
		.mock.calls.map(([input]) => pathOf(input as RequestInfo | URL));
}

function draw(path: string) {
	const router = createRouter({
		routeTree,
		basepath: "/ui",
		history: createMemoryHistory({ initialEntries: [path] }),
	});
	onNavigate(routerNavigation(router.history, BASE));
	render(<RouterProvider router={router} />);
	return router;
}

const PLUGIN: UIPluginInfo = {
	name: "orch",
	version: "0.1.0",
	base_url: "/ui/plugins/orch/",
	entry_url: "/ui/plugins/orch/index.js",
	styles: [],
	isolation: "none",
	contributes: { aiModel: ["activity"], aiModels: ["inUse"] },
	plugin: "orch",
};

beforeEach(() => {
	startFakingMatchMedia();
	window.history.replaceState({}, "", "/");
	session.setState({ state: "unknown" });
	resetPeopleForTests();
	clear();
	localStorage.clear();
	registerPlugins([]);
	setGenerated(null, null);
	plugins.setState({ counts: {}, loaded: true });
	new QuietEventSource("/ui/events");
});

afterEach(() => {
	stopFakingMatchMedia();
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
});

describe("the AI page", () => {
	it("with no plugin says so, and lists 50 of 400 models; search finds number 399", async () => {
		const models = Array.from({ length: 400 }, (_, index) => ({
			provider: "openrouter",
			name: `model-${index}`,
		}));
		udl((path) => (path === "/ai/models" ? answer(200, { models, problems: [] }) : undefined));
		draw("/ui/ai");
		await waitFor(() =>
			expect(screen.getByText("No plugin reports what a model has worked on.")).toBeTruthy(),
		);
		await waitFor(() =>
			expect(screen.getByText("Showing 50 of 400 models; search to narrow.")).toBeTruthy(),
		);
		expect(screen.getAllByRole("link", { name: /^model-/ })).toHaveLength(50);
		fireEvent.change(screen.getByRole("searchbox", { name: /Search models/ }), {
			target: { value: "model-399" },
		});
		expect(screen.getByRole("link", { name: "model-399" })).toBeTruthy();
	});

	it("keeps a read's error until the next good read", async () => {
		let calls = 0;
		const waiting: { resolve: ((response: Response) => void) | null } = { resolve: null };
		udl((path) => {
			if (path !== "/ai/models") return undefined;
			calls += 1;
			if (calls === 1) {
				return answer(500, {
					code: "udl_error",
					message: "the models are down",
					hint: null,
					retry_after: null,
					tool: null,
				});
			}
			return new Promise<Response>((resolve) => {
				waiting.resolve = resolve;
			});
		});
		draw("/ui/ai");
		expect(await screen.findByText("the models are down")).toBeTruthy();
		act(() => {
			publishChange({ workspace: "default", kind: "ai_provider", resource: "workspace" });
		});
		await waitFor(() => expect(calls).toBe(2));
		expect(screen.getByText("the models are down")).toBeTruthy();
		waiting.resolve?.(answer(200, { models: [], problems: [] }));
		await waitFor(() => expect(screen.queryByText("the models are down")).toBeNull());
	});

	it("a provider that is down says so in the models place and still shows the rest", async () => {
		udl((path) =>
			path === "/ai/models"
				? answer(200, {
						models: [{ provider: "openrouter", name: "one" }],
						problems: ["openrouter: the provider is down"],
					})
				: undefined,
		);
		draw("/ui/ai");
		await waitFor(() => expect(screen.getByText("openrouter: the provider is down")).toBeTruthy());
		expect(screen.getByRole("link", { name: "one" })).toBeTruthy();
	});

	it("a model without anything, and a filter in the address", async () => {
		udl(() => undefined);
		draw("/ui/ai/models/openrouter/deepseek%2Fdeepseek-v4.1?kind=task&project=udl");
		expect(
			await screen.findByRole("heading", { level: 1, name: "deepseek/deepseek-v4.1" }),
		).toBeTruthy();
		expect(screen.getByText("No plugin reports what a model has worked on.")).toBeTruthy();
	});

	it("the model's page has the trail AI › model and its title is remembered", async () => {
		udl(() => undefined);
		draw("/ui/ai/models/openrouter/deepseek/deepseek-v4.1");
		expect(
			await screen.findByRole("heading", { level: 1, name: "deepseek/deepseek-v4.1" }),
		).toBeTruthy();
		const nav = await screen.findByRole("navigation", { name: "Breadcrumb" });
		expect(nav.textContent).toContain("AI");
		expect(nav.textContent).toContain("deepseek/deepseek-v4.1");
	});

	it("draws the plugin's model page with filters from the address and updates the address", async () => {
		setPlugins([PLUGIN], []);
		registerPlugins([PLUGIN]);
		bundle.model = (target, props) => {
			const drawIt = (next: typeof props) => {
				target.innerHTML = `<p>${next.provider}|${next.name}|${next.kind}|${next.project}</p><button type="button">Only tasks</button>`;
				target.querySelector("button")?.addEventListener("click", () => {
					next.onFilter({ kind: "task", project: next.project });
				});
			};
			drawIt(props);
			return { update: (next) => drawIt(next as typeof props), unmount: () => {} };
		};
		udl(() => undefined);
		const router = draw("/ui/ai/models/openrouter/deepseek/deepseek-v4.1?kind=chat&project=udl");
		expect(await screen.findByText("openrouter|deepseek/deepseek-v4.1|chat|udl")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Only tasks" }));
		await waitFor(() =>
			expect(router.state.location.search).toEqual({ kind: "task", project: "udl" }),
		);
	});

	it("draws the in-use table from the plugin with addresses that keep the workspace and encode parts", async () => {
		setPlugins([PLUGIN], []);
		setPlugins([PLUGIN], []);
		registerPlugins([PLUGIN]);
		bundle.models = (target, props) => {
			target.innerHTML = `<a href="${props.modelHref("openrouter", "a:b@c d/e")}">A model</a>`;
			return { update: () => {}, unmount: () => {} };
		};
		udl(() => undefined);
		window.history.replaceState({}, "", "/ui/w/default/");
		draw("/ui/ai");
		const link = await screen.findByRole("link", { name: "A model" });
		expect(link.getAttribute("href")).toBe("/ui/w/default/ai/models/openrouter/a%3Ab%40c%20d/e");
		expect(link.getAttribute("href")).not.toContain("%2F");
	});

	it("asks orch for nothing when the person may not read it", async () => {
		setPlugins([PLUGIN], []);
		registerPlugins([PLUGIN]);
		udl(() => undefined, { people: true, reads: ["ai"] });
		draw("/ui/ai");
		expect(await screen.findByText("No plugin reports what a model has worked on.")).toBeTruthy();
		expect(calledPaths().filter((path) => path.startsWith("/plugins/orch"))).toEqual([]);
	});

	it("a model's page asks orch for nothing when the person may not read it", async () => {
		setPlugins([PLUGIN], []);
		registerPlugins([PLUGIN]);
		udl(() => undefined, { people: true, reads: ["ai"] });
		draw("/ui/ai/models/-/deepseek/deepseek-v4.1");
		expect(
			await screen.findByRole("heading", { level: 1, name: "deepseek/deepseek-v4.1" }),
		).toBeTruthy();
		expect(screen.getByText("No plugin reports what a model has worked on.")).toBeTruthy();
		expect(calledPaths().filter((path) => path.startsWith("/plugins/orch"))).toEqual([]);
	});
});

describe("model addresses", () => {
	it("encode each part of the name and never a slash", () => {
		window.history.replaceState({}, "", "/ui/w/default/");
		expect(modelPageHref("openrouter", "a:b@c d/e")).toBe(
			"/ui/w/default/ai/models/openrouter/a%3Ab%40c%20d/e",
		);
	});
});
