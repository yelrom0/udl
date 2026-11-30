/**
 * The navbar's header point (29.16): what a plugin draws beside the theme switch, on every page
 * — orch's bell, which says how many things wait on a person. The shell draws each contribution
 * in the registry's order, and nothing at all when no plugin fills the point.
 */

import type { HeaderProps, UIContext } from "@udl/ui-sdk";
import { contextOf } from "../plugins/context";
import { navigate } from "../plugins/navigation";
import type { Contribution, Registry } from "../plugins/registry";
import { shellRegistry } from "../plugins/shell";
import { PluginSlot } from "../plugins/slot";
import { usePlugins } from "../stores/plugins";

/** The context the shell itself draws with (its own contributions have no plugin's info). */
function shellContext(): UIContext {
	return contextOf({
		info: {
			name: "udl",
			version: "0.1.0",
			base_url: "/ui/",
			entry_url: "",
			styles: [],
			isolation: "none",
			contributes: {},
			plugin: null,
		},
		navigate,
	});
}

/** Every header contribution the page has, from the registry (the shell's own, or a test's). */
function fillingsOf(registry: Registry): readonly Contribution<HeaderProps>[] {
	return registry.point("header").every();
}

/** What the navbar draws: one contribution per plugin that fills the point. */
export function HeaderPoint({
	ctx = shellContext(),
	registry = shellRegistry,
}: Partial<HeaderProps> & {
	readonly registry?: Registry;
}): React.ReactElement {
	// (The plugins' manifests, so a contribution appears once udl's list has been read.)
	usePlugins();
	const fillings = fillingsOf(registry);
	return (
		<div className="udl-header-slot">
			{fillings.map((filling) => (
				<PluginSlot
					key={filling.key}
					point="header"
					props={{ ctx }}
					registry={registry}
					lookup={filling.key}
					replace
				/>
			))}
		</div>
	);
}
