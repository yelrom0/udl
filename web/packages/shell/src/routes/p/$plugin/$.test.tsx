/**
 * A plugin's own page (18.9's `<PluginSlot>`): `/ui/p/<plugin>/<anything>`. A page is loaded from
 * scratch on a link, so on its first draw it has no plugins: it waits for udl's list before it
 * decides that the plugin has no page of its own — otherwise the page udl generates draws first,
 * with every operation's form on it, and a person (or a test) is answering the wrong form.
 */

import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { GeneratedPlugin } from "../../../generated/spec";
import type { UIPluginInfo } from "../../../stores/plugins";
import { startFakingMatchMedia, stopFakingMatchMedia } from "../../../test-setup";
import { PluginPageView } from "./$";

/** What udl says the `orch` UI plugin is, as `/ui/plugins.json` answers it. */
const ORCH: UIPluginInfo = {
	name: "orch",
	version: "0.1.0",
	base_url: "/ui/plugins/orch/",
	entry_url: "/ui/plugins/orch/index.js",
	styles: [],
	isolation: "none",
	contributes: {},
	plugin: "orch",
};

/** The page udl generates for `orch`, as `/ui/generated.json` answers it: its title is what
 * says the generated page drew rather than the plugin's own. */
const GENERATED: GeneratedPlugin = {
	name: "orch",
	kind: "apps",
	title: "The orchestrator, as udl draws it",
	summary: "",
	has_ui_plugin: true,
	operations: [],
	settings: null,
	accounts: null,
	event_types: [],
};

beforeEach(() => {
	startFakingMatchMedia();
	localStorage.clear();
});

afterEach(() => {
	stopFakingMatchMedia();
	vi.restoreAllMocks();
});

describe("a plugin's own page", () => {
	it("waits for the plugins' list rather than drawing the page udl generates", () => {
		render(
			<PluginPageView
				generated={GENERATED}
				generatedError={null}
				generatedLoaded
				loaded={false}
				manifests={[]}
				path="questions/Q-1"
				plugin="orch"
				search={{}}
			/>,
		);

		expect(screen.getByLabelText("Loading the plugin")).toBeTruthy();
		expect(screen.queryByText(GENERATED.title)).toBeNull();
	});

	it("draws the page udl generates once the list says the plugin has no UI plugin", () => {
		render(
			<PluginPageView
				generated={GENERATED}
				generatedError={null}
				generatedLoaded
				loaded
				manifests={[]}
				path="questions/Q-1"
				plugin="orch"
				search={{}}
			/>,
		);

		expect(screen.getByText(GENERATED.title)).toBeTruthy();
	});

	it("falls back to the page udl generates for a page its UI plugin does not have", () => {
		render(
			<PluginPageView
				generated={GENERATED}
				generatedError={null}
				generatedLoaded
				loaded
				manifests={[ORCH]}
				path="questions/Q-1"
				plugin="orch"
				search={{}}
			/>,
		);

		expect(screen.getByText(GENERATED.title)).toBeTruthy();
	});

	it("says a UI plugin has no such page when udl has nothing generated for it", () => {
		render(
			<PluginPageView
				generated={undefined}
				generatedError={null}
				generatedLoaded
				loaded
				manifests={[ORCH]}
				path="questions/Q-1"
				plugin="orch"
				search={{}}
			/>,
		);

		expect(screen.getByText(/has no page/)).toBeTruthy();
	});
});
