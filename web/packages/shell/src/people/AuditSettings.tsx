/**
 * The audit log's settings: whether it is on, and which kinds of calls and details it keeps.
 * What the config file sets is shown but not changeable here; the server refuses it too.
 */

import type { components } from "@udl/api";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";

type Choices = components["schemas"]["AuditChoices"];
type Status = components["schemas"]["AuditStatus"];
type ChoicesRequest = components["schemas"]["SetAuditChoicesRequest"];

const KINDS: readonly (readonly [keyof Choices, string])[] = [
	["changes", "Changes by a person"],
	["automations", "Automations and udl itself"],
	["ai_changes", "Changes by an AI"],
	["ai_reads", "Reads by an AI"],
	["reads", "Reads by a person"],
	["sensitive_reads", "Sensitive reads (transcripts, exports, the log itself)"],
	["refused", "Refused or failed calls"],
	["streams", "Live views opening and closing"],
	["sign_ins", "Signing in, tokens and devices"],
];

const DETAILS: readonly (readonly [keyof Choices, string])[] = [
	["request", "The request's values"],
	["ai_contents", "What an AI asked and was answered, whole"],
	["address", "The address it came from"],
	["program", "The program (user agent)"],
	["credential", "Which token or session"],
	["links", "The run, chat or agent session it belongs to"],
	["changed", "What it changed"],
];

function Toggle({
	label,
	on,
	disabled,
	onChange,
}: {
	label: string;
	on: boolean;
	disabled: boolean;
	onChange: (next: boolean) => void;
}) {
	return (
		<label className="flex items-center gap-2">
			<input
				type="checkbox"
				aria-label={label}
				className="toggle toggle-sm"
				checked={on}
				disabled={disabled}
				onChange={(event) => onChange(event.target.checked)}
			/>
			<span>{label}</span>
		</label>
	);
}

export function AuditSettings() {
	const [status, setStatus] = useState<Status | null>(null);
	const [said, setSaid] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	const load = useCallback(async () => {
		try {
			const answer = await api.call("get_audit_status", undefined);
			setStatus(answer);
			setSaid(null);
		} catch (error) {
			setSaid(error instanceof Error ? error.message : String(error));
		}
	}, []);

	useEffect(() => {
		void load();
	}, [load]);

	const change = useCallback(
		async (body: ChoicesRequest) => {
			setBusy(true);
			try {
				await api.call("set_audit_choices", body);
				await load();
			} catch (error) {
				setSaid(error instanceof Error ? error.message : String(error));
			} finally {
				setBusy(false);
			}
		},
		[load],
	);

	const setEnabled = useCallback(
		async (enabled: boolean) => {
			setBusy(true);
			try {
				await api.call("set_audit_enabled", { enabled });
				await load();
			} catch (error) {
				setSaid(error instanceof Error ? error.message : String(error));
			} finally {
				setBusy(false);
			}
		},
		[load],
	);

	const configuredNames = status?.configured_choices ?? [];
	const configured = new Set(configuredNames);
	const choices = status?.choices;

	return (
		<section id="audit-log" className="my-8 flex flex-col gap-4">
			<h2 className="text-xl font-bold">Audit log</h2>
			{status === null ? (
				<p className="opacity-70">{said ?? "Reading the audit log's settings…"}</p>
			) : (
				<>
					<Toggle
						label="Record an audit log"
						on={status.enabled}
						disabled={busy || configured.has("enabled")}
						onChange={(next) => void setEnabled(next)}
					/>
					{status.enabled && status.signed === false ? (
						<p className="text-warning">
							Checkpoints cannot be signed: the secret store is not available.
						</p>
					) : null}
					{configuredNames.length > 0 ? (
						<p className="opacity-70">
							Set in the config file, so not changeable here: {configuredNames.join(", ")}
						</p>
					) : null}
					<div className="flex flex-wrap gap-2">
						{(["least", "standard", "everything"] as const).map((preset) => (
							<button
								key={preset}
								type="button"
								className="btn btn-sm"
								disabled={busy}
								onClick={() => void change({ set: preset })}
							>
								{preset === "least" ? "Least" : preset === "standard" ? "Standard" : "Everything"}
							</button>
						))}
					</div>
					{choices !== undefined ? (
						<div className="grid gap-4 md:grid-cols-2">
							<fieldset className="flex flex-col gap-2">
								<legend className="font-semibold">What gets an entry</legend>
								{KINDS.map(([name, label]) => (
									<Toggle
										key={name}
										label={label}
										on={choices[name]}
										disabled={busy || configured.has(name)}
										onChange={(next) => void change({ [name]: next })}
									/>
								))}
							</fieldset>
							<fieldset className="flex flex-col gap-2">
								<legend className="font-semibold">What an entry holds</legend>
								{DETAILS.map(([name, label]) => (
									<Toggle
										key={name}
										label={label}
										on={choices[name]}
										disabled={busy || configured.has(name)}
										onChange={(next) => void change({ [name]: next })}
									/>
								))}
							</fieldset>
						</div>
					) : null}
					{said !== null ? <p className="text-error">{said}</p> : null}
				</>
			)}
		</section>
	);
}
