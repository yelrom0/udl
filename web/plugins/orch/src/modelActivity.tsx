/**
 * What one model has worked on (20.12): the open tasks of agents whose current model it is
 * ("Now"), and the recent tasks, chats and comment answers that used it ("Recently"). Only
 * titles, links and counts are shown — never a transcript, a prompt or an answer.
 */

import type { AIModelProps, JsonValue } from "@udl/ui-sdk";
import type { Component } from "@udl/ui-sdk/react";
import { useEffect, useState } from "react";
import { KeyLink } from "./keyLink";
import { asArray, asNumber, asObject, asText, messageOf } from "./json";
import { rememberChat } from "./stores/chat";
import { workspaceHref } from "./workspace";

interface Row {
	readonly kind: string;
	readonly title: string;
	readonly project: string;
	readonly key: string;
	readonly agent: string;
	readonly state: string;
	readonly start: string;
	readonly end: string;
	readonly turns: number;
	readonly tokens: number;
	readonly cost: number | null;
}

function rowsOf(value: JsonValue | undefined): Row[] {
	return asArray(value).map((one) => {
		const row = asObject(one);
		const cost = row.cost;
		return {
			kind: asText(row.kind),
			title: asText(row.title),
			project: asText(row.project),
			key: asText(row.key),
			agent: asText(row.agent),
			state: asText(row.state),
			start: asText(row.start),
			end: asText(row.end),
			turns: asNumber(row.turns),
			tokens: asNumber(row.tokens),
			cost: typeof cost === "number" ? cost : typeof cost === "string" ? Number(cost) : null,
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

function ago(at: string): string {
	const then = new Date(at);
	if (Number.isNaN(then.getTime())) {
		return at;
	}
	const seconds = (then.getTime() - Date.now()) / 1000;
	const steps: readonly (readonly [number, Intl.RelativeTimeFormatUnit])[] = [
		[60, "second"],
		[60, "minute"],
		[24, "hour"],
		[7, "day"],
		[4.35, "week"],
		[12, "month"],
	];
	const said = new Intl.RelativeTimeFormat(undefined, { numeric: "auto" });
	let value = seconds;
	for (const [size, unit] of steps) {
		if (Math.abs(value) < size) {
			return Math.abs(value) < 1 ? "just now" : said.format(Math.round(value), unit);
		}
		value /= size;
	}
	return said.format(Math.round(value), "year");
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
	return <KeyLink kind="task" label={row.key} title={row.title} />;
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
		</li>
	);
}

/** The model's activity: filters, Now, Recently (50 a page), and a way to the next page. */
export const ModelActivity: Component<AIModelProps> = ({ ctx, provider, name, kind, project, onFilter }) => {
	const [now, setNow] = useState<readonly Row[]>([]);
	const [recent, setRecent] = useState<readonly Row[]>([]);
	const [total, setTotal] = useState(0);
	const [offset, setOffset] = useState(0);
	const [loading, setLoading] = useState(true);
	const [error, setError] = useState<string | null>(null);
	const [tick, setTick] = useState(0);

	useEffect(() => {
		setOffset(0);
	}, [kind, project, provider, name]);

	useEffect(() => {
		const stopSession = ctx.events.subscribe("orch.session.*", () => {
			setTick((one) => one + 1);
		});
		const stopTask = ctx.events.subscribe("orch.task.changed", () => {
			setTick((one) => one + 1);
		});
		const stopChat = ctx.events.subscribe("orch.chat.*", () => {
			setTick((one) => one + 1);
		});
		return () => {
			stopSession();
			stopTask();
			stopChat();
		};
	}, [ctx]);

	useEffect(() => {
		let live = true;
		setLoading(true);
		setError(null);
		const request: Record<string, string | number> = {
			model: name,
			limit: 50,
			offset,
		};
		if (provider !== "") {
			request.provider = provider;
		}
		if (kind !== "") {
			request.kind = kind;
		}
		if (project !== "") {
			request.project = project;
		}
		void ctx
			.call("orch_model_activity", request)
			.then((answer) => {
				if (!live) {
					return;
				}
				const said = asObject(answer);
				setNow(rowsOf(said.now));
				setRecent(rowsOf(said.recent));
				setTotal(asNumber(said.total, asArray(said.recent).length));
			})
			.catch((failure: unknown) => {
				if (live) {
					setError(messageOf(failure));
				}
			})
			.finally(() => {
				if (live) {
					setLoading(false);
				}
			});
		return () => {
			live = false;
		};
	}, [ctx, provider, name, kind, project, offset, tick]);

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
					<input
						className="input input-sm"
						onChange={(event) => {
							onFilter({ kind, project: event.target.value });
						}}
						placeholder="Every project"
						type="text"
						value={project}
					/>
				</label>
			</div>
			{error !== null && <p className="text-error">{error}</p>}
			{loading && now.length === 0 && recent.length === 0 && (
				<p className="opacity-70">Reading what it worked on…</p>
			)}
			<section className="flex flex-col gap-2">
				<h2 className="text-lg font-semibold">Now</h2>
				{now.length === 0 ? (
					<p className="text-sm opacity-70">Nothing is running on this model now.</p>
				) : (
					<ul aria-label="Now" className="flex flex-col gap-1">
						{now.map((row) => (
							<ActivityRow key={`${row.kind}:${row.key}:${row.start}`} row={row} />
						))}
					</ul>
				)}
			</section>
			<section className="flex flex-col gap-2">
				<h2 className="text-lg font-semibold">Recently</h2>
				{recent.length === 0 ? (
					<p className="text-sm opacity-70">It has not worked on anything yet.</p>
				) : (
					<ul aria-label="Recently" className="flex flex-col gap-1">
						{recent.map((row) => (
							<ActivityRow key={`${row.kind}:${row.key}:${row.end || row.start}`} row={row} />
						))}
					</ul>
				)}
				{total > 50 && (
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
							{`${offset + 1}–${Math.min(offset + 50, total)} of ${total}`}
						</span>
						<button
							className="btn btn-xs btn-ghost"
							disabled={offset + 50 >= total}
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
