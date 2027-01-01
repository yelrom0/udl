/**
 * What one model has worked on (20.12): the open tasks of agents whose current model it is
 * ("Now"), and the recent tasks, chats and comment answers that used it ("Recently"). Only
 * titles, links and counts are shown — never a transcript, a prompt or an answer.
 *
 * The models in use are drawn beside it, by this plugin, through the `aiModels` point, so the
 * shell knows nothing of the orchestrator.
 */

import type { AIModelProps, AIModelsProps, JsonValue } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useState } from "react";
import { counted } from "./format";
import { useModelActivity, useReading } from "./hooks";
import { ago } from "./inbox/ago";
import { asArray, asNumber, asObject, asText, messageOf } from "./json";
import { KeyLink } from "./keyLink";
import { rememberChat } from "./stores/chat";
import type { ActivityRow as Row } from "./stores/modelActivity";
import { useProjectList } from "./stores/project";
import { workspaceHref } from "./workspace";

interface UsedModel {
	readonly provider: string;
	readonly name: string;
	readonly running: number;
	readonly last_used: string | null;
}

function usedModels(value: JsonValue | undefined): UsedModel[] {
	return asArray(asObject(value).models).map((one) => {
		const row = asObject(one);
		return {
			provider: asText(row.provider),
			name: asText(row.name),
			running: asNumber(row.running),
			last_used: asText(row.last_used) === "" ? null : asText(row.last_used),
		};
	});
}

function kindWord(kind: string): string {
	switch (kind) {
		case "task":
			return "Task";
		case "chat":
			return "Chat";
		case "comment":
			return "Comment";
		default:
			return kind;
	}
}

function RowLink({ row }: { readonly row: Row }) {
	if (row.kind === "chat") {
		return (
			<a
				className="link"
				href={workspaceHref("/ui/panel/orch/chat")}
				onClick={() => {
					rememberChat(row.key);
				}}
			>
				{row.title === "" ? row.key : row.title}
			</a>
		);
	}
	if (row.key === "") {
		return <span>{row.title}</span>;
	}
	return <KeyLink kind="task" label={row.key} project={row.project} title={row.title} />;
}

function ActivityRow({ row }: { readonly row: Row }) {
	const when = row.end || row.start;
	return (
		<li className="flex flex-wrap items-baseline gap-2 rounded border border-base-content/10 p-2 text-sm">
			<span className="badge badge-ghost badge-sm">{kindWord(row.kind)}</span>
			<RowLink row={row} />
			{row.project !== "" && <span className="text-xs opacity-60">{row.project}</span>}
			{row.agent !== "" && (
				<a
					className="link text-xs"
					href={workspaceHref(`/ui/p/orch/agents/${encodeURIComponent(row.agent)}`)}
				>
					{row.agent}
				</a>
			)}
			{when !== "" && (
				<time className="text-xs opacity-60" dateTime={when} title={when}>
					{ago(when)}
				</time>
			)}
			<span className="ml-auto text-xs opacity-60">
				{`${row.turns} ${row.turns === 1 ? "call" : "calls"}`}
			</span>
			{row.tokens > 0 && (
				<span className="text-xs opacity-60">{`${counted(row.tokens)} tokens`}</span>
			)}
			{row.cost !== null && <span className="text-xs opacity-60">{`$${row.cost.toFixed(2)}`}</span>}
		</li>
	);
}

/** The models in use (20.12), drawn on the AI page: running now and last used, each linking to
 * its model's page. */
export const ModelsInUse: Component<AIModelsProps> = ({ ctx, modelHref }) => {
	const [used, setUsed] = useState<readonly UsedModel[]>([]);
	const [loaded, setLoaded] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const reading = useReading(!loaded && error === null);

	useEffect(() => {
		let live = true;
		void ctx
			.call("orch_models_in_use", {})
			.then((answer) => {
				if (live) {
					setUsed(usedModels(answer));
				}
			})
			.catch((failure: unknown) => {
				if (live) {
					setError(messageOf(failure));
				}
			})
			.finally(() => {
				if (live) {
					setLoaded(true);
				}
			});
		return () => {
			live = false;
		};
	}, [ctx]);

	if (error !== null) {
		return <p className="text-error">{error}</p>;
	}
	if (reading) {
		return <p className="opacity-70">Reading the models in use…</p>;
	}
	if (used.length === 0) {
		return null;
	}
	return (
		<section className="flex flex-col gap-1">
			<h2 className="text-xl font-semibold">In use</h2>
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
						<tr key={`${one.provider}\u0000${one.name}`}>
							<td>
								<a className="link font-mono" href={modelHref(one.provider, one.name)}>
									{one.name}
								</a>
							</td>
							<td>{one.provider}</td>
							<td>{one.running}</td>
							<td>{one.last_used === null ? "–" : ago(one.last_used)}</td>
						</tr>
					))}
				</tbody>
			</table>
		</section>
	);
};

/** The model's activity: filters, Now, Recently (50 a page), and a way to the next page. */
export const ModelActivity: Component<AIModelProps> = ({
	ctx,
	provider,
	name,
	kind,
	project,
	onFilter,
}) => {
	const filter = `${provider}\u0000${name}\u0000${kind}\u0000${project}`;
	const [page, setPage] = useState({ filter, offset: 0 });
	const offset = page.filter === filter ? page.offset : 0;
	const setOffset = (change: (one: number) => number) => {
		setPage((one) => ({ filter, offset: change(one.filter === filter ? one.offset : 0) }));
	};
	const { projects } = useProjectList(ctx, true);
	const state = useModelActivity(ctx, provider, name, kind, project, offset);
	const reading = useReading(!state.loaded && state.error === null);
	const answered = state.loaded && state.error === null;

	return (
		<section className="flex flex-col gap-4">
			<div className="flex flex-wrap items-end gap-3">
				<label className="flex flex-col text-xs">
					<span className="opacity-70">Kind</span>
					<select
						className="select select-sm"
						onChange={(event) => {
							onFilter({ kind: event.target.value, project });
						}}
						value={kind}
					>
						<option value="">All kinds</option>
						<option value="task">Tasks</option>
						<option value="chat">Chats</option>
						<option value="comment">Comments</option>
					</select>
				</label>
				<label className="flex flex-col text-xs">
					<span className="opacity-70">Project</span>
					<select
						className="select select-sm"
						onChange={(event) => {
							onFilter({ kind, project: event.target.value });
						}}
						value={project}
					>
						<option value="">Every project</option>
						{projects.map((one) => (
							<option key={one.name} value={one.name}>
								{one.title}
							</option>
						))}
					</select>
				</label>
			</div>
			{state.error !== null && <p className="text-error">{state.error}</p>}
			{reading && <p className="opacity-70">Reading what it worked on…</p>}
			<section className="flex flex-col gap-2">
				<h2 className="text-lg font-semibold">Now</h2>
				{state.now.length === 0 ? (
					answered && <p className="text-sm opacity-70">Nothing is running on this model now.</p>
				) : (
					<ul aria-label="Now" className="flex flex-col gap-1">
						{state.now.map((row) => (
							<ActivityRow key={`${row.kind}:${row.key}:${row.start}`} row={row} />
						))}
					</ul>
				)}
			</section>
			<section className="flex flex-col gap-2">
				<h2 className="text-lg font-semibold">Recently</h2>
				{state.recent.length === 0 ? (
					answered && <p className="text-sm opacity-70">It has not worked on anything yet.</p>
				) : (
					<ul aria-label="Recently" className="flex flex-col gap-1">
						{state.recent.map((row) => (
							<ActivityRow key={`${row.kind}:${row.key}:${row.end || row.start}`} row={row} />
						))}
					</ul>
				)}
				{state.total > 50 && (
					<div className="flex items-center gap-2 text-xs">
						<button
							className="btn btn-xs btn-ghost"
							disabled={offset === 0}
							onClick={() => {
								setOffset((one) => Math.max(0, one - 50));
							}}
							type="button"
						>
							Previous
						</button>
						<span className="opacity-60">
							{`${offset + 1}–${Math.min(offset + 50, state.total)} of ${state.total}`}
						</span>
						<button
							className="btn btn-xs btn-ghost"
							disabled={offset + 50 >= state.total}
							onClick={() => {
								setOffset((one) => one + 50);
							}}
							type="button"
						>
							Next
						</button>
					</div>
				)}
			</section>
		</section>
	);
};
