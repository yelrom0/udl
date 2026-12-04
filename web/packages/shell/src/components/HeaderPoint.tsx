/**
 * The navbar's header point (29.16): what a plugin draws beside the theme switch, on every page
 * — orch's bell, which says how many things wait on a person. The shell draws each contribution
 * in the registry's order, and nothing at all when no plugin fills the point.
 */

import type { HeaderProps } from "@udl/ui-sdk";
import type { Contribution, Registry } from "../plugins/registry";
import { shellRegistry } from "../plugins/shell";
import { PluginSlot } from "../plugins/slot";
import { usePlugins } from "../stores/plugins";

/** Every header contribution the page has, from the registry (the shell's own, or a test's). */
function fillingsOf(registry: Registry): readonly Contribution<HeaderProps>[] {
	return registry.point("header").every();
}

/** What the navbar draws: one contribution per plugin that fills the point. */
export function HeaderPoint({
	registry = shellRegistry,
}: {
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
					props={{}}
					registry={registry}
					lookup={filling.key}
					replace
				/>
			))}
		</div>
	);
}
