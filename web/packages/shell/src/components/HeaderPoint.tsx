/**
 * The navbar's header point (29.16): what a plugin draws beside the theme switch, on every page
 * — orch's bell, which says how many things wait on a person. The shell draws each contribution
 * in the registry's order, and nothing at all when no plugin fills the point.
 */

import { Icon } from "@udl/ui";
import type { HeaderProps } from "@udl/ui-sdk";
import { useEffect } from "react";
import { mayReadPlugin } from "../people/nav";
import { usePeople } from "../people/store";
import type { Contribution, Registry } from "../plugins/registry";
import { shellRegistry } from "../plugins/shell";
import { PluginSlot } from "../plugins/slot";
import { usePlugins } from "../stores/plugins";
import { basePath } from "../workspace";

/** Every header contribution at one place, from the registry (the shell's own, or a test's). */
function fillingsOf(
	registry: Registry,
	place: "start" | "end",
): readonly Contribution<HeaderProps>[] {
	return registry
		.point("header")
		.every()
		.filter((filling) => (filling.place ?? "end") === place);
}

/** What the navbar draws at one place: one contribution per plugin that fills it. */
export function HeaderPoint({
	registry = shellRegistry,
	place = "end",
}: {
	readonly registry?: Registry;
	readonly place?: "start" | "end";
}): React.ReactElement | null {
	// (The plugins' manifests, so a contribution appears once udl's list has been read.)
	const manifests = usePlugins();
	const viewer = usePeople((people) => people.viewer);
	const hubAdmin = usePeople((people) => people.hubAdmin);
	const reads = usePeople((people) => people.reads);
	const isPerson = viewer === "person";
	const unseenNotices = usePeople((people) => people.unseenNotices);
	const loadNotices = usePeople((people) => people.loadNotices);
	useEffect(() => {
		if (place === "end" && isPerson) {
			void loadNotices();
		}
	}, [place, isPerson, loadNotices]);
	const fillings = fillingsOf(registry, place).filter((filling) =>
		mayReadPlugin(filling.plugin.name, manifests, reads, hubAdmin, isPerson),
	);
	if (place === "start") {
		return (
			<>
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
			</>
		);
	}
	return (
		<div className="udl-header-slot">
			{place === "end" && isPerson && unseenNotices > 0 ? (
				<a
					href={`${basePath()}/account`}
					className="btn btn-sm btn-ghost btn-square relative max-[359px]:w-7"
					aria-label={`Changes, ${unseenNotices} unseen`}
					title={`Changes, ${unseenNotices} unseen`}
				>
					<Icon name="activity" className="size-4" />
					<span
						className="badge badge-xs badge-warning absolute top-0 right-0 px-1 leading-none"
						aria-hidden="true"
					>
						{unseenNotices > 99 ? "99+" : unseenNotices}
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
