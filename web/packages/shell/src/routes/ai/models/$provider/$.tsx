/**
 * One model's page (20.12): what it is working on now and what it has worked on lately, from
 * the plugins that contribute to the `aiModel` point. A model's name has slashes, so it is a
 * splat route; the provider is the first part, the rest is the model's own name. The kind and
 * project filters live in the address.
 */

import { createFileRoute } from "@tanstack/react-router";
import { useEffect } from "react";
import { mayReadPlugin } from "../../../../people/nav";
import { usePeople } from "../../../../people/store";
import { shellRegistry } from "../../../../plugins/shell";
import { PluginSlot } from "../../../../plugins/slot";
import { usePlugins } from "../../../../stores/plugins";
import { rememberTitle } from "../../../../stores/visited";

interface ModelSearch {
	readonly kind: string;
	readonly project: string;
}

export const Route = createFileRoute("/ai/models/$provider/$")({
	validateSearch: (search: Record<string, unknown>): ModelSearch => ({
		kind: typeof search.kind === "string" ? search.kind : "",
		project: typeof search.project === "string" ? search.project : "",
	}),
	component: ModelPage,
});

function decoded(value: string): string {
	try {
		return decodeURIComponent(value);
	} catch {
		return value;
	}
}

function ModelPage() {
	const params = Route.useParams();
	const search = Route.useSearch();
	const navigate = Route.useNavigate();
	const manifests = usePlugins();
	const viewer = usePeople((people) => people.viewer);
	const hubAdmin = usePeople((people) => people.hubAdmin);
	const reads = usePeople((people) => people.reads);
	const isPerson = viewer === "person";
	const mayRead = (plugin: string): boolean =>
		mayReadPlugin(plugin, manifests, reads, hubAdmin, isPerson);
	const provider = params.provider === "-" ? "" : decoded(params.provider);
	const name = decoded(params._splat ?? "");
	const kind = search.kind ?? "";
	const project = search.project ?? "";
	const hasPlugin = shellRegistry
		.point("aiModel")
		.every()
		.some((one) => mayRead(one.plugin.name));

	useEffect(() => {
		rememberTitle(name);
	}, [name]);

	return (
		<section className="my-6 flex flex-col gap-4">
			<h1 className="text-2xl font-bold font-mono">{name}</h1>
			{provider !== "" && <p className="text-sm opacity-70">{provider}</p>}
			{hasPlugin ? (
				<PluginSlot
					point="aiModel"
					props={{
						provider,
						name,
						kind,
						project,
						onFilter: (next) => {
							void navigate({
								search: { kind: next.kind, project: next.project },
								replace: true,
							});
						},
					}}
					allow={mayRead}
				/>
			) : (
				<p className="opacity-70">No plugin reports what a model has worked on.</p>
			)}
		</section>
	);
}
