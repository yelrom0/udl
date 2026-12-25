/**
 * The audit log's settings: whether it is on, and which kinds of calls and details it keeps.
 * Changes are chosen first; a sentence says what will no longer be recorded; Save sends them.
 * What the config file sets is shown but not changeable here; the server refuses it too.
 */

import { UdlError, type components } from "@udl/api";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";

type Choices = components["schemas"]["AuditChoices"];
type Status = components["schemas"]["AuditStatus"];
type ChoicesRequest = components["schemas"]["SetAuditChoicesRequest"];

type ChoiceName = keyof Choices;

const KINDS: readonly (readonly [ChoiceName, string])[] = [
	["changes", "Changes by a person — a person changes something."],
	["automations", "Automations and udl itself — an automation, a schedule or udl changes something."],
	["ai_changes", "Changes by an AI — an AI changes something."],
	["ai_reads", "Reads by an AI — an AI reads something."],
	["reads", "Reads by a person — a person reads something."],
	[
		"sensitive_reads",
		"Sensitive reads — someone reads transcripts, exports, the log itself or another person's sessions.",
	],
	["refused", "Refused or failed calls — a call is refused or fails."],
	["streams", "Live views opening and closing — a live view opens and closes."],
	["sign_ins", "MCP clients connecting — an MCP client connects (mcp.connected)."],
];

const DETAILS: readonly (readonly [ChoiceName, string])[] = [
	["request", "The request's values — keep what was asked."],
	["ai_contents", "What an AI asked and was answered, whole — keep both sides of an AI call."],
	["address", "The address it came from — keep where the call came from."],
	["program", "The program (user agent) — keep which program called."],
	["credential", "Which token or session — keep the credential used."],
	["links", "The run, chat or agent session it belongs to — keep what it belongs to."],
];

const CHOICE_NAMES: readonly ChoiceName[] = [...KINDS, ...DETAILS].map(([name]) => name);

const STANDARD: Choices = {
	changes: true,
	automations: true,
	ai_changes: true,
	ai_reads: true,
	reads: false,
	sensitive_reads: true,
	refused: true,
	streams: true,
	sign_ins: true,
	request: true,
	ai_contents: true,
	address: true,
	program: true,
	credential: true,
	links: true,
	changed: true,
};

const LEAST: Choices = {
	...STANDARD,
	ai_reads: false,
	reads: false,
	sensitive_reads: false,
	streams: false,
	request: false,
	ai_contents: false,
	address: false,
	program: false,
	credential: false,
	links: false,
	changed: false,
};

const EVERYTHING: Choices = { ...STANDARD, reads: true, changed: true };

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
		<label className="flex items-start gap-2">
			<input
				type="checkbox"
				aria-label={label}
				className="toggle toggle-sm mt-0.5"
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
	const [draft, setDraft] = useState<Choices | null>(null);
	const [draftEnabled, setDraftEnabled] = useState(false);
	const [denied, setDenied] = useState(false);
	const [said, setSaid] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);

	const load = useCallback(async () => {
		try {
			const answer = await api.call("get_audit_status", undefined);
			setStatus(answer);
			setDraft(answer.choices ?? STANDARD);
			setDraftEnabled(answer.enabled);
			setDenied(false);
			setSaid(null);
		} catch (error) {
			if (error instanceof UdlError && error.status === 403) {
				setDenied(true);
				return;
			}
			setSaid(error instanceof Error ? error.message : String(error));
		}
	}, []);

	useEffect(() => {
		void load();
	}, [load]);

	const configuredNames = status?.configured_choices ?? [];
	const configured = new Set<string>(configuredNames);
	const currentChoices: Choices = status?.choices ?? STANDARD;

	const save = useCallback(async () => {
		if (status === null || draft === null) return;
		setBusy(true);
		try {
			const body: ChoicesRequest = {};
			let choicesChanged = false;
			for (const name of CHOICE_NAMES) {
				if (draft[name] !== currentChoices[name]) {
					body[name] = draft[name];
					choicesChanged = true;
				}
			}
			if (choicesChanged) {
				await api.call("set_audit_choices", body);
			}
			if (draftEnabled !== status.enabled) {
				await api.call("set_audit_enabled", { enabled: draftEnabled });
			}
			await load();
		} catch (error) {
			setSaid(error instanceof Error ? error.message : String(error));
		} finally {
			setBusy(false);
		}
	}, [draft, draftEnabled, load, status]);

	const applyPreset = useCallback(
		(preset: Choices) => {
			if (status === null || draft === null) return;
			const next: Choices = { ...preset };
			for (const name of configuredNames) {
				if ((CHOICE_NAMES as readonly string[]).includes(name)) {
					next[name as ChoiceName] = currentChoices[name as ChoiceName];
				}
			}
			setDraft(next);
		},
		[configuredNames, currentChoices, draft, status],
	);

	if (denied) return null;
	if (status === null || draft === null) {
		return (
			<section id="audit-log" className="my-8 flex flex-col gap-4">
				<h2 className="text-xl font-bold">Audit log</h2>
				<p className="opacity-70">{said ?? "Reading the audit log's settings…"}</p>
			</section>
		);
	}

	const dirty =
		draftEnabled !== status.enabled ||
		CHOICE_NAMES.some((name) => draft[name] !== currentChoices[name]);
	const stopped: string[] = [];
	if (status.enabled && !draftEnabled) stopped.push("the whole audit log");
	for (const name of CHOICE_NAMES) {
		if (currentChoices[name] && !draft[name]) stopped.push(name);
	}
	const stoppedText =
		stopped.length === 0
			? "Nothing will stop being recorded."
			: `Will no longer be recorded: ${stopped.join(", ")}.`;
	const configuredMain = status.configured !== null && status.configured !== undefined;
	const mainLocked = busy || configuredMain;

	return (
		<section id="audit-log" className="my-8 flex flex-col gap-4">
			<h2 className="text-xl font-bold">Audit log</h2>
			<Toggle
				label="Record an audit log"
				on={draftEnabled}
				disabled={mainLocked}
				onChange={(next) => setDraftEnabled(next)}
			/>
			{configuredMain ? (
				<p className="text-sm opacity-70">
					Set in the config file, so it cannot be changed here: [audit] enabled.
				</p>
			) : null}
			{status.enabled && status.signed === false ? (
				<p className="text-warning">
					Checkpoints cannot be signed: the secret store is not available.
				</p>
			) : null}
			{configuredNames.length > 0 ? (
				<p className="text-sm opacity-70">
					Set in the config file, so not changeable here: {configuredNames.join(", ")}.
				</p>
			) : null}
			<div className="flex flex-wrap gap-2">
				{(["least", "standard", "everything"] as const).map((preset) => (
					<button
						key={preset}
						type="button"
						className="btn btn-sm"
						disabled={busy}
						onClick={() =>
							applyPreset(
								preset === "least"
									? LEAST
									: preset === "standard"
										? STANDARD
										: EVERYTHING,
							)
						}
					>
						{preset === "least" ? "Least" : preset === "standard" ? "Standard" : "Everything"}
					</button>
				))}
			</div>
			<div className="grid gap-4 md:grid-cols-2">
				<fieldset className="flex flex-col gap-2">
					<legend className="font-semibold">What gets an entry</legend>
					{KINDS.map(([name, label]) => (
						<Toggle
							key={name}
							label={label}
							on={draft[name]}
							disabled={busy || configured.has(name)}
							onChange={(next) => setDraft({ ...draft, [name]: next })}
						/>
					))}
				</fieldset>
				<fieldset className="flex flex-col gap-2">
					<legend className="font-semibold">What an entry holds</legend>
					{DETAILS.map(([name, label]) => (
						<Toggle
							key={name}
							label={label}
							on={draft[name]}
							disabled={busy || configured.has(name)}
							onChange={(next) => setDraft({ ...draft, [name]: next })}
						/>
					))}
				</fieldset>
			</div>
			<p role="status">{stoppedText}</p>
			<div className="flex items-center gap-2">
				<button type="button" className="btn btn-primary" disabled={busy || !dirty} onClick={() => void save()}>
					Save
				</button>
				{said !== null ? <p className="text-error">{said}</p> : null}
			</div>
		</section>
	);
}
