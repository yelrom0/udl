/**
 * A plugin's own page: `p/<plugin>/<anything>`, the route a plugin's nav item and links go to.
 *
 * When its UI plugin lists the path (`inbox`, `message/$id`), the contribution is drawn in its
 * own shadow root, with the path's `$name`s (18.9's `<PluginSlot>`). When it does not — no UI
 * plugin, or no such page — the page is the one udl generates from what the plugin has (24.6),
 * and a plugin udl does not list says so.
 *
 * A page is loaded from scratch when a link goes to it, so its first draw has no plugins at all:
 * it waits for udl's list (the spinner) before it decides that the plugin has no page of its own.
 * Otherwise the generated page draws first, with every operation's form on it, and whoever is
 * answering is answering the wrong form — a race a slow machine loses (29.6's e2e found it).
 */

import { createFileRoute, useParams } from "@tanstack/react-router";
import { Breadcrumbs } from "@udl/ui-sdk/react";
import { useEffect } from "react";
import { Placeholder } from "../../../components/Placeholder";
import { PluginPage as GeneratedPage, NoSuchPlugin } from "../../../generated/PluginPage";
import type { GeneratedPlugin } from "../../../generated/spec";
import { matchRoute, searchOf } from "../../../plugins/routes";
import { PluginSlot } from "../../../plugins/slot";
import {
	useGeneratedError,
	useGeneratedLoaded,
	useGeneratedPlugin,
} from "../../../stores/generated";
import { type UIPluginInfo, usePlugins, usePluginsLoaded } from "../../../stores/plugins";
import { cameFrom, normalizePath, rememberTitle } from "../../../stores/visited";
import { basePath } from "../../../workspace";

/** A generated plugin page's trail: Settings › Plugins › its name, and the way back. */
function GeneratedTrail({ plugin }: { readonly plugin: string }) {
	useEffect(() => {
		rememberTitle(plugin);
	}, [plugin]);
	const base = basePath();
	const crumbs = [
		{ label: "Settings", href: `${base}/settings` },
		{ label: "Plugins", href: `${base}/plugins` },
		{ label: plugin },
	];
	const previous = cameFrom();
	const here = normalizePath(window.location.pathname);
	const onTrail =
		previous === null ||
		previous.path === here ||
		["/settings", "/plugins"].includes(previous.path);
	const back =
		previous !== null && !onTrail
			? { label: previous.title === "" ? previous.path : previous.title, href: previous.address }
			: undefined;
	return <Breadcrumbs back={back} crumbs={crumbs} />;
}

export const Route = createFileRoute("/p/$plugin/$")({
	component: PluginPage,
});

function PluginPage() {
	const { plugin, _splat } = useParams({ from: "/p/$plugin/$" });
	const search = Route.useSearch();
	const manifests = usePlugins();
	const loaded = usePluginsLoaded();
	const generated = useGeneratedPlugin(plugin);
	const generatedLoaded = useGeneratedLoaded();
	const error = useGeneratedError();
	return (
		<PluginPageView
			generated={generated}
			generatedError={error}
			generatedLoaded={generatedLoaded}
			loaded={loaded}
			manifests={manifests}
			path={_splat ?? ""}
			plugin={plugin}
			search={searchOf(search)}
		/>
	);
}

/**
 * The page's drawing, as the route's parameters and the two lists give it — `plugin` and `path`
 * for what it is, `manifests` and `generated` for what may draw it, and `loaded` for whether the
 * plugins' own list has answered (what says a plugin has no page of its own).
 */
export function PluginPageView({
	plugin,
	path,
	manifests,
	loaded,
	generated,
	generatedLoaded,
	generatedError,
	search,
}: {
	readonly plugin: string;
	readonly path: string;
	readonly manifests: readonly UIPluginInfo[];
	readonly loaded: boolean;
	readonly generated: GeneratedPlugin | undefined;
	readonly generatedLoaded: boolean;
	readonly generatedError: string | null;
	readonly search: Record<string, string>;
}) {
	const known = manifests.find((manifest) => manifest.name === plugin);
	const matched = known === undefined ? null : matchRoute(known.contributes.routes ?? [], path);
	if (known !== undefined && matched !== null) {
		return (
			<section className="my-6">
				<PluginSlot
					point="routes"
					lookup={plugin}
					props={{ path: matched.route, params: matched.params, search }}
				/>
			</section>
		);
	}
	if (!loaded) {
		// (Before `/ui/plugins.json` has answered — a reload, a direct link — the page does not
		// know whether this plugin has a page of its own, and udl's generated one is not a
		// stand-in for it.)
		return (
			<section className="my-6">
				<output className="loading loading-spinner" aria-label="Loading the plugin" />
			</section>
		);
	}
	if (generated !== undefined) {
		// (No UI plugin, or no such page in it: udl's generated page is what draws, 24.6.)
		return (
			<section className="my-6">
				<GeneratedTrail plugin={plugin} />
				{/* (Every manifest may guide it: a UI-only plugin's as much as its own, 24.7.) */}
				<GeneratedPage plugin={generated} manifests={manifests} />
			</section>
		);
	}
	if (known !== undefined) {
		return (
			<>
				<GeneratedTrail plugin={plugin} />
				<Placeholder
					title={`${known.name} ${known.version}`}
					note={`This plugin has no page "${path}".`}
				/>
			</>
		);
	}
	// (The plugins' list has answered and this plugin is not in it; udl's own list may not have
	// yet, and a list that could not be read is said as itself.)
	if (!generatedLoaded) {
		return (
			<section className="my-6">
				<output className="loading loading-spinner" aria-label="Loading the plugin" />
			</section>
		);
	}
	if (generatedError !== null) {
		return (
			<section className="my-6">
				<div role="alert" className="alert alert-error">
					<span>{generatedError}</span>
				</div>
			</section>
		);
	}
	return (
		<section className="my-6">
			<GeneratedTrail plugin={plugin} />
			<NoSuchPlugin name={plugin} />
		</section>
	);
}
