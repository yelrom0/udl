/**
 * One model's page (20.12): what it is working on now and what it has worked on lately, from
 * the plugins that contribute to the `aiModel` point. A model's name has slashes, so it is a
 * splat route; the provider is the first part, the rest is the model's own name. The kind and
 * project filters live in the address.
 */

import { createFileRoute } from "@tanstack/react-router";
import { useState } from "react";
import { PluginSlot } from "../../../../plugins/slot";
import { shellRegistry } from "../../../../plugins/shell";
import { usePlugins } from "../../../../stores/plugins";
import { basePath } from "../../../../workspace";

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

function putSearch(kind: string, project: string): void {
	const query = new URLSearchParams();
	if (kind !== "") {
		query.set("kind", kind);
	}
	if (project !== "") {
		query.set("project", project);
	}
	const said = query.toString();
	window.history.replaceState(
		null,
		"",
		`${window.location.pathname}${said === "" ? "" : `?${said}`}`,
	);
}

function ModelPage() {
	const params = Route.useParams();
	const initial = Route.useSearch();
	const manifests = usePlugins();
	const provider = params.provider === "-" ? "" : decoded(params.provider);
	const name = decoded(params._splat ?? "");
	const [kind, setKind] = useState(initial.kind);
	const [project, setProject] = useState(initial.project);
	const hasPlugin = (() => {
		void manifests;
		return shellRegistry.point("aiModel").every().length > 0;
	})();

	return (
		<section className="my-6 flex flex-col gap-4">
			<nav aria-label="Breadcrumb" className="text-sm opacity-70">
				<a className="link" href={`${basePath()}/ai`}>
					AI
				</a>
				<span aria-hidden="true"> › </span>
				<span className="font-mono">{name}</span>
			</nav>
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
							setKind(next.kind);
							setProject(next.project);
							putSearch(next.kind, next.project);
						},
					}}
				/>
			) : (
				<p className="opacity-70">No plugin reports what a model has worked on.</p>
			)}
		</section>
	);
}
