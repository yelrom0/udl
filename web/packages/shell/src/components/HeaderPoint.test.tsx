/**
 * The navbar's header point (29.16): a plugin fills it with what the header draws beside the
 * theme switch — orch's bell is the first — and the shell draws every contribution in the order
 * the registry has them. The point is drawn on every page, so a count is live wherever the
 * person is.
 */

import { render, screen } from "@testing-library/react";
import type { HeaderProps, Mount, PluginIdentity } from "@udl/ui-sdk";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type Contribution, Registry } from "../plugins/registry";
import { startFakingMatchMedia, stopFakingMatchMedia } from "../test-setup";
import { HeaderPoint } from "./HeaderPoint";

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
function registryWith(entries: readonly [string, PluginIdentity][]): Registry {
	const registry = new Registry();
	for (const [key, plugin] of entries) {
		const contribution: Contribution<HeaderProps> = {
			plugin,
			key,
			id: key,
			entry: key,
			mount: filling(key).mount,
		};
		registry.point("header").add(key, contribution);
	}
	return registry;
}

beforeEach(() => {
	startFakingMatchMedia();
	localStorage.clear();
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
});
