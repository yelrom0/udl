/**
 * The navbar's header point (29.16): what a plugin draws beside the theme switch, on every page
 * — orch's bell, which says how many things wait on a person. The shell draws each contribution
 * in the registry's order, and nothing at all when no plugin fills the point.
 */

import type { HeaderProps } from "@udl/ui-sdk";
import { useEffect } from "react";
import { mayReadPlugin } from "../people/nav";
import { usePeople } from "../people/store";
import type { Contribution, Registry } from "../plugins/registry";
import { shellRegistry } from "../plugins/shell";
import { PluginSlot } from "../plugins/slot";
import { usePlugins } from "../stores/plugins";
import { basePath } from "../workspace";
import { Icon } from "./Icon";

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
	const manifests = usePlugins();
	const viewer = usePeople((people) => people.viewer);
	const hubAdmin = usePeople((people) => people.hubAdmin);
	const reads = usePeople((people) => people.reads);
	const isPerson = viewer === "person";
	const unseenNotices = usePeople((people) => people.unseenNotices);
	const loadNotices = usePeople((people) => people.loadNotices);
	useEffect(() => {
		if (isPerson) {
			void loadNotices();
		}
	}, [isPerson, loadNotices]);
	const fillings = fillingsOf(registry).filter((filling) =>
		mayReadPlugin(filling.plugin.name, manifests, reads, hubAdmin, isPerson),
	);
	return (
		<div className="udl-header-slot">
			{isPerson && unseenNotices > 0 ? (
				<a
					href={`${basePath()}/account`}
					className="btn btn-ghost btn-sm gap-1 px-2"
					aria-label={`Changes, ${unseenNotices} unseen`}
					title={`Changes, ${unseenNotices} unseen`}
				>
					<Icon name="activity" className="size-4" />
					<span className="badge badge-warning badge-sm" aria-hidden="true">
						{unseenNotices}
					</span>
					<span className="sr-only"> {unseenNotices} unseen</span>
				</a>
			) : null}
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
