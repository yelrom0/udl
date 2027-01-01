/**
 * `/ui/plugins.json`, into the store: the UI plugins the page may load, and the bundles udl
 * refused. A list the page cannot read is a problem it shows, never a page that fails to open.
 */

import type { Contributions, Generated } from "@udl/ui-sdk";
import { onlyTexts } from "@udl/ui-sdk/read";
import * as z from "zod/mini";
import { setPlugins } from "../stores/plugins";
import { workspaceFetch } from "../workspace";
import { registerPlugins } from "./shell";

/** Where udl lists the UI plugins (18.7). */
export const PLUGINS_URL = "/ui/plugins.json";

/** An object, kept as it came: udl checked the manifest against its schema before it listed it. */
const fromManifest = <Part>() =>
	z.custom<Part>((value) => typeof value === "object" && value !== null);

/** What udl says a plugin is (`UIPluginInfo`, 18.7). */
const Plugin = z.object({
	name: z.string(),
	version: z.string(),
	base_url: z.string(),
	entry_url: z.string(),
	styles: z.array(z.string()),
	isolation: z.enum(["shadow", "none"]),
	contributes: fromManifest<Contributions>(),
	plugin: z.nullable(z.string()),
	// (Its guidance is read tolerantly where it is used: this only says it is an object.)
	generated: z.exactOptional(z.nullable(fromManifest<Generated>())),
	problems: z.exactOptional(onlyTexts),
});

/** What `/ui/plugins.json` answers (`UIPluginList`), with the bundles it refused. */
const PluginList = z.object({
	plugins: z.array(Plugin),
	problems: z._default(
		z.nullable(z.array(z.object({ origin: z.string(), error: z.string() }))),
		[],
	),
});

/** The list, or a problem that says why the page has none. */
export async function loadPlugins(
	fetch: typeof globalThis.fetch = (input, init) => workspaceFetch(input, init),
): Promise<void> {
	try {
		const response = await fetch(PLUGINS_URL, { credentials: "same-origin" });
		if (!response.ok) {
			setPlugins([], [{ origin: PLUGINS_URL, error: `udl answered ${response.status}` }]);
			registerPlugins([]);
			return;
		}
		const list = z.safeParse(PluginList, await response.json());
		if (!list.success) {
			// (Not a list at all: said as a problem, and the shell's own pages are all there are.)
			setPlugins(
				[],
				[{ origin: PLUGINS_URL, error: "udl answered something that is not a plugin list" }],
			);
			registerPlugins([]);
			return;
		}
		setPlugins(list.data.plugins, list.data.problems ?? []);
		registerPlugins(list.data.plugins);
	} catch (error) {
		const said = error instanceof Error ? error.message : String(error);
		setPlugins([], [{ origin: PLUGINS_URL, error: said }]);
		registerPlugins([]);
	}
}

/** The one plugin-list request the page starts (in `main.tsx`), shared with `landing()` so a
 * signed-in person waits for the same answer instead of asking udl a second time. */
let loading: Promise<void> | null = null;

export function loadPluginsOnce(): Promise<void> {
	loading ??= loadPlugins();
	return loading;
}

/** Forget the shared request (tests, which serve a different list in each case). */
export function forgetPluginsList(): void {
	loading = null;
}
