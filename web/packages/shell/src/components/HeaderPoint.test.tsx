/**
 * The navbar's header point (29.16): a plugin fills it with what the header draws beside the
 * theme switch — orch's bell is the first — and the shell draws every contribution in the order
 * the registry has them. The point is drawn on every page, so a count is live wherever the
 * person is.
 */

import { act, render, screen } from "@testing-library/react";
import type { HeaderProps, Mount, PluginIdentity } from "@udl/ui-sdk";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { usePeople } from "../people/store";
import { type Contribution, Registry } from "../plugins/registry";
import { plugins, setPlugins, type UIPluginInfo } from "../stores/plugins";
import { startFakingMatchMedia, stopFakingMatchMedia } from "../test-setup";
import { HeaderPoint } from "./HeaderPoint";

const ORCH_INFO: UIPluginInfo = {
	name: "orch",
	version: "0.1.0",
	base_url: "/ui/plugins/orch/",
	entry_url: "/ui/plugins/orch/index.js",
	styles: [],
	isolation: "none",
	contributes: {},
	plugin: "orch",
};

const ORCH: PluginIdentity = { name: "orch", version: "0.1.0", baseUrl: "/ui/plugins/orch/" };
const HELP: PluginIdentity = { name: "help", version: "1.0.0", baseUrl: "/ui/plugins/help/" };

/** What a test's header contribution draws: a button that says its own key. */
function filling(key: string): { mount: Mount<HeaderProps> } {
	const mount: Mount<HeaderProps> = (target) => {
		target.innerHTML = "";
		const button = document.createElement("button");
		button.textContent = key;
		target.append(button);
		return { update: () => {}, unmount: () => {} };
	};
	return { mount };
}

/** A registry with the contributions a test names, in order. */
function registryWith(
	entries: readonly ([string, PluginIdentity] | [string, PluginIdentity, "start" | "end"])[],
): Registry {
	const registry = new Registry();
	for (const [key, plugin, place] of entries) {
		const contribution: Contribution<HeaderProps> = {
			plugin,
			key,
			id: key,
			entry: key,
			...(place === undefined ? {} : { place }),
			mount: filling(key).mount,
		};
		registry.point("header").add(key, contribution);
	}
	return registry;
}

beforeEach(() => {
	startFakingMatchMedia();
	localStorage.clear();
	usePeople.setState({ viewer: "unknown", hubAdmin: false, reads: [] });
	plugins.setState({ manifests: [], problems: [], errors: [], loaded: false });
});

afterEach(() => {
	stopFakingMatchMedia();
	vi.restoreAllMocks();
});

describe("the header point", () => {
	it("draws what a plugin contributes", async () => {
		const registry = registryWith([["orch/bell", ORCH]]);

		render(<HeaderPoint registry={registry} />);

		await screen.findByRole("button", { name: "orch/bell" });
	});

	it("draws nothing when no plugin fills it", () => {
		const registry = registryWith([]);

		const { container } = render(<HeaderPoint registry={registry} />);

		expect(container.querySelector(".udl-header-slot")?.childElementCount).toBe(0);
	});

	it("draws each contribution once, in the registry's order", async () => {
		const registry = registryWith([
			["orch/bell", ORCH],
			["help/bell", HELP],
		]);

		render(<HeaderPoint registry={registry} />);
		await screen.findByRole("button", { name: "orch/bell" });

		const drawn = screen.getAllByRole("button").map((one) => one.textContent);
		expect(drawn).toEqual(["orch/bell", "help/bell"]);
	});

	it("draws a contribution only when the person may read its plugin's area", async () => {
		setPlugins([ORCH_INFO], []);
		usePeople.setState({ viewer: "person", hubAdmin: false, reads: [] });
		const registry = registryWith([["orch/bell", ORCH]]);

		render(<HeaderPoint registry={registry} />);
		expect(screen.queryByRole("button", { name: "orch/bell" })).toBeNull();

		act(() => {
			usePeople.setState({ reads: ["orch"] });
		});
		await screen.findByRole("button", { name: "orch/bell" });
	});

	it("shows the count of unseen changes by others until they are seen", async () => {
		const calls: string[] = [];
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				calls.push(String(input));
				return new Response(JSON.stringify({ notices: [], unseen: 2 }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				});
			}),
		);
		usePeople.setState({ viewer: "person", hubAdmin: false, reads: [], unseenNotices: 0 });

		render(<HeaderPoint registry={new Registry()} />);

		const link = await screen.findByRole("link", { name: /Changes/ });
		expect(link.getAttribute("href")).toBe("/ui/account");
		expect(link.getAttribute("aria-label")).toBe("Changes, 2 unseen");
		expect(link.getAttribute("title")).toBe("Changes, 2 unseen");
		expect(link.textContent).toContain("2 unseen");
		expect(link.querySelector(".badge")?.textContent).toBe("2");
		expect(calls).toContain("/hub/notices");
		act(() => {
			usePeople.setState({ unseenNotices: 0 });
		});
		expect(screen.queryByRole("link", { name: /Changes/ })).toBeNull();
	});

	it("draws it for a hub admin, and for a UI-only plugin without a read area", async () => {
		setPlugins([{ ...ORCH_INFO, name: "templar", plugin: null }], []);
		usePeople.setState({ viewer: "person", hubAdmin: true, reads: [] });
		const adminRegistry = registryWith([["orch/bell", ORCH]]);

		render(<HeaderPoint registry={adminRegistry} />);
		await screen.findByRole("button", { name: "orch/bell" });

		act(() => {
			usePeople.setState({ hubAdmin: false, reads: [] });
		});
		const uiOnly = registryWith([["templar/note", { ...ORCH, name: "templar" }]]);
		render(<HeaderPoint registry={uiOnly} />);
		await screen.findByRole("button", { name: "templar/note" });
	});

	it("shows the unseen-changes badge only at the end, once, with both places drawn", async () => {
		let loads = 0;
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => {
				loads += 1;
				return new Response(JSON.stringify({ notices: [], unseen: 2 }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				});
			}),
		);
		usePeople.setState({ viewer: "person", hubAdmin: false, reads: [], unseenNotices: 2 });
		const registry = registryWith([
			["orch/project", ORCH, "start"],
			["orch/bell", ORCH],
		]);

		const { container } = render(
			<>
				<HeaderPoint place="start" registry={registry} />
				<HeaderPoint place="end" registry={registry} />
			</>,
		);
		await screen.findByRole("link", { name: /Changes/ });
		expect(screen.getAllByRole("link", { name: /Changes/ })).toHaveLength(1);
		expect(container.querySelectorAll(".badge")).toHaveLength(1);
		expect(loads).toBe(1);
	});

	it("keeps a big number short at the icon's corner, and says it whole (45.43)", () => {
		usePeople.setState({ viewer: "person", hubAdmin: false, reads: [], unseenNotices: 120 });
		render(<HeaderPoint registry={new Registry()} />);

		const link = screen.getByRole("link", { name: "Changes, 120 unseen" });
		expect(link.textContent).toContain("99+");
	});

	it("draws nothing at an empty start, not even a slot", () => {
		usePeople.setState({ viewer: "person", hubAdmin: false, reads: [], unseenNotices: 2 });
		const { container } = render(<HeaderPoint place="start" registry={registryWith([])} />);
		expect(container.innerHTML).toBe("");
	});

	it("draws each contribution at its place: start beside the workspace, end (the default) beside the theme", async () => {
		const registry = registryWith([
			["orch/project", ORCH, "start"],
			["orch/bell", ORCH],
		]);

		const start = render(<HeaderPoint place="start" registry={registry} />);
		await screen.findByRole("button", { name: "orch/project" });
		expect(screen.queryByRole("button", { name: "orch/bell" })).toBeNull();
		start.unmount();

		const end = render(<HeaderPoint registry={registry} />);
		await screen.findByRole("button", { name: "orch/bell" });
		expect(screen.queryByRole("button", { name: "orch/project" })).toBeNull();
		end.unmount();

		render(<HeaderPoint place="end" registry={registry} />);
		await screen.findByRole("button", { name: "orch/bell" });
		expect(screen.queryByRole("button", { name: "orch/project" })).toBeNull();
	});
});
