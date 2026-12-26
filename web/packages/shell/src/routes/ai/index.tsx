/**
 * The AI page (20.12): the models udl knows, the ones in use first, and a search over the rest.
 * What a model has worked on comes from a plugin through the `aiModel` point; without one the
 * page says so in one line and still draws the models. The generated operations stay below.
 */

import { createFileRoute } from "@tanstack/react-router";
import { useEffect, useMemo, useState } from "react";
import { api } from "../../api";
import { TimeAgo } from "../../components/TimeAgo";
import { OperationsTab } from "../../generated/Operations";
import type { GeneratedOperation, GeneratedPlugin } from "../../generated/spec";
import { shellRegistry } from "../../plugins/shell";
import { useGeneratedPlugin } from "../../stores/generated";
import { usePlugins } from "../../stores/plugins";
import { basePath } from "../../workspace";

export const Route = createFileRoute("/ai/")({
	component: AIPage,
});

interface ListedModel {
	readonly provider: string;
	readonly name: string;
}

interface UsedModel extends ListedModel {
	readonly running: number;
	readonly last_used: string | null;
}

const OPERATIONS: readonly string[] = ["list_ai_providers", "list_ai_models", "set_ai_provider"];
const PAGE = 50;

/** The address of a model's own page (`-` is a model without a provider). */
export function modelPageHref(provider: string, name: string): string {
	return `${basePath()}/ai/models/${encodeURIComponent(provider === "" ? "-" : provider)}/${encodeURIComponent(name)}`;
}

function listedModels(value: unknown): ListedModel[] {
	if (typeof value !== "object" || value === null || !("models" in value)) {
		return [];
	}
	const models = (value as { models?: unknown }).models;
	if (!Array.isArray(models)) {
		return [];
	}
	return models.flatMap((one: unknown) => {
		if (typeof one !== "object" || one === null) {
			return [];
		}
		const row = one as { provider?: unknown; name?: unknown };
		if (typeof row.provider !== "string" || typeof row.name !== "string") {
			return [];
		}
		return [{ provider: row.provider, name: row.name }];
	});
}

function listedProblems(value: unknown): string[] {
	if (typeof value !== "object" || value === null || !("problems" in value)) {
		return [];
	}
	const problems = (value as { problems?: unknown }).problems;
	return Array.isArray(problems)
		? problems.filter((one): one is string => typeof one === "string")
		: [];
}

function usedModels(value: unknown): UsedModel[] {
	if (typeof value !== "object" || value === null || !("models" in value)) {
		return [];
	}
	const models = (value as { models?: unknown }).models;
	if (!Array.isArray(models)) {
		return [];
	}
	return models.flatMap((one: unknown) => {
		if (typeof one !== "object" || one === null) {
			return [];
		}
		const row = one as { provider?: unknown; name?: unknown; running?: unknown; last_used?: unknown };
		if (typeof row.provider !== "string" || typeof row.name !== "string") {
			return [];
		}
		return [
			{
				provider: row.provider,
				name: row.name,
				running: typeof row.running === "number" ? row.running : 0,
				last_used: typeof row.last_used === "string" ? row.last_used : null,
			},
		];
	});
}

function keyOf(model: ListedModel): string {
	return `${model.provider}\u0000${model.name}`;
}

function AIPage() {
	const generated = useGeneratedPlugin("udl");
	const manifests = usePlugins();
	const [models, setModels] = useState<readonly ListedModel[]>([]);
	const [problems, setProblems] = useState<readonly string[]>([]);
	const [used, setUsed] = useState<readonly UsedModel[]>([]);
	const [search, setSearch] = useState("");
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState<string | null>(null);
	const hasModelPlugin = useMemo(() => {
		// (The manifests are the dependency: the registry fills as they arrive.)
		void manifests;
		return shellRegistry.point("aiModel").every().length > 0;
	}, [manifests]);

	useEffect(() => {
		let live = true;
		setLoading(true);
		setError(null);
		void (async () => {
			try {
				const answer: unknown = await api.call("list_ai_models");
				if (!live) {
					return;
				}
				setModels(listedModels(answer));
				setProblems(listedProblems(answer));
			} catch (failure) {
				if (live) {
					setError(failure instanceof Error ? failure.message : String(failure));
				}
			} finally {
				if (live) {
					setLoading(false);
				}
			}
			if (!hasModelPlugin) {
				return;
			}
			try {
				const answer: unknown = await api.callNamed("orch_models_in_use", {});
				if (live) {
					setUsed(usedModels(answer));
				}
			} catch {
				// (The plugin may be present but its orchestrator not installed: no in-use list.)
			}
		})();
		return () => {
			live = false;
		};
	}, [hasModelPlugin]);

	const usedKeys = useMemo(() => new Set(used.map(keyOf)), [used]);
	const others = useMemo(() => {
		const query = search.trim().toLowerCase();
		return models
			.filter((one) => !usedKeys.has(keyOf(one)))
			.filter(
				(one) =>
					query === "" ||
					`${one.provider}/${one.name}`.toLowerCase().includes(query) ||
					one.name.toLowerCase().includes(query),
			)
			.slice(0, PAGE);
	}, [models, search, usedKeys]);

	const mine: readonly GeneratedOperation[] =
		generated === undefined
			? []
			: generated.operations.filter((one) => OPERATIONS.includes(one.name));
	const shown: GeneratedPlugin | undefined =
		generated === undefined ? undefined : { ...generated, operations: mine };

	return (
		<section className="my-6 flex flex-col gap-6">
			<h1 className="text-2xl font-bold">AI</h1>
			<section className="flex flex-col gap-3">
				<h2 className="text-xl font-semibold">Models</h2>
				{error !== null && <p className="text-error">{error}</p>}
				{loading && <p className="opacity-70">Reading the models…</p>}
				{problems.map((problem) => (
					<p className="text-warning" key={problem}>
						{problem}
					</p>
				))}
				{!hasModelPlugin && (
					<p className="opacity-70">No plugin reports what a model has worked on.</p>
				)}
				{used.length > 0 && (
					<section className="flex flex-col gap-1">
						<h3 className="font-semibold">In use</h3>
						<table className="table table-sm">
							<thead>
								<tr>
									<th>Model</th>
									<th>Provider</th>
									<th>Running now</th>
									<th>Last used</th>
								</tr>
							</thead>
							<tbody>
								{used.map((one) => (
									<tr key={keyOf(one)}>
										<td>
											<a className="link font-mono" href={modelPageHref(one.provider, one.name)}>
												{one.name}
											</a>
										</td>
										<td>{one.provider}</td>
										<td>{one.running}</td>
										<td>{one.last_used === null ? "–" : <TimeAgo at={one.last_used} />}</td>
									</tr>
								))}
							</tbody>
						</table>
					</section>
				)}
				<label className="input input-sm flex items-center gap-2">
					<span className="text-sm opacity-70">Search models</span>
					<input
						className="grow"
						onChange={(event) => {
							setSearch(event.target.value);
						}}
						placeholder="Filter by name or provider"
						type="search"
						value={search}
					/>
				</label>
				{others.length === 0 ? (
					!loading && <p className="opacity-70">No other model matches.</p>
				) : (
					<table className="table table-sm">
						<thead>
							<tr>
								<th>Model</th>
								<th>Provider</th>
							</tr>
						</thead>
						<tbody>
							{others.map((one) => (
								<tr key={keyOf(one)}>
									<td>
										<a className="link font-mono" href={modelPageHref(one.provider, one.name)}>
											{one.name}
										</a>
									</td>
									<td>{one.provider}</td>
								</tr>
							))}
						</tbody>
					</table>
				)}
				{models.length > others.length + used.length && (
					<p className="text-xs opacity-60">
						{`Showing ${others.length} of ${models.length - used.length} models; search to narrow.`}
					</p>
				)}
			</section>
			<section className="flex flex-col gap-3">
				<h2 className="text-xl font-semibold">Operations</h2>
				{shown === undefined ? (
					<p className="opacity-70">Reading what works here…</p>
				) : shown.operations.length === 0 ? (
					<p className="opacity-70">No operation here yet.</p>
				) : (
					<OperationsTab api={api} plugin={shown} />
				)}
			</section>
		</section>
	);
}
