/**
 * The audit log's settings: whether it is on, and which kinds of calls and details it keeps.
 * Changes are chosen first; a sentence says what will no longer be recorded; Save sends them.
 * What the config file sets is shown but not changeable here; the server refuses it too.
 */

import { type components, UdlError } from "@udl/api";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api";

type Choices = components["schemas"]["AuditChoices"];
type Status = components["schemas"]["AuditStatus"];
type ChoicesRequest = components["schemas"]["SetAuditChoicesRequest"];

type ChoiceName = keyof Choices;

const KINDS: readonly (readonly [ChoiceName, string, string])[] = [
	["changes", "Changes by a person", "Without it you can't see who changed something."],
	[
		"automations",
		"Automations and udl itself",
		"Without it you can't see what a schedule or udl did.",
	],
	["ai_changes", "Changes by an AI", "Without it you can't see what an AI changed."],
	["ai_reads", "Reads by an AI", "Without it you can't see what an AI read."],
	["reads", "Reads by a person", "Without it you can't see what a person read."],
	[
		"sensitive_reads",
		"Sensitive reads",
		"Without it you can't see who read transcripts, exports, the log or another person's sessions.",
	],
	[
		"refused",
		"Refused, failed or not-found calls",
		"Without it you can't see calls that were refused, failed, or found nothing.",
	],
	["streams", "Live views", "Without it you can't see live views opening and closing."],
	["sign_ins", "MCP clients connecting", "Without it you can't see which MCP client connected."],
];

const DETAILS: readonly (readonly [ChoiceName, string, string])[] = [
	["request", "The request's values", "Without it you can't see what was asked."],
	[
		"ai_contents",
		"What an AI asked and was answered",
		"Without it you can't see either side of an AI call.",
	],
	[
		"address",
		"The address",
		"Where a call came from. Without it you can't tell where somebody signed in from.",
	],
	[
		"program",
		"The program",
		"Which program called (its user agent). Without it you can't tell what called.",
	],
	[
		"credential",
		"The credential",
		"Which token, session or device called. Without it you can't tell which was used.",
	],
	[
		"links",
		"The links",
		"The run, chat or agent session it belongs to. Without it you can't follow the call.",
	],
];

const ALL: readonly (readonly [ChoiceName, string, string])[] = [...KINDS, ...DETAILS];
const CHOICE_NAMES: readonly ChoiceName[] = ALL.map(([name]) => name);

const NO_CHOICES: Choices = {
	changes: false,
	automations: false,
	ai_changes: false,
	ai_reads: false,
	reads: false,
	sensitive_reads: false,
	refused: false,
	streams: false,
	sign_ins: false,
	request: false,
	ai_contents: false,
	address: false,
	program: false,
	credential: false,
	links: false,
};

function isChoiceName(name: string): name is ChoiceName {
	return ALL.some(([key]) => key === name);
}

function choiceTitle(name: ChoiceName): string {
	const found = ALL.find(([key]) => key === name);
	return found ? found[1] : name;
}

function Toggle({
	title,
	sentence,
	on,
	disabled,
	onChange,
}: {
	title: string;
	sentence: string;
	on: boolean;
	disabled: boolean;
	onChange: (next: boolean) => void;
}) {
	return (
		<label className="flex items-start gap-2">
			<input
				type="checkbox"
				aria-label={title}
				className="toggle toggle-sm mt-0.5"
				checked={on}
				disabled={disabled}
				onChange={(event) => onChange(event.target.checked)}
			/>
			<span className="flex flex-col">
				<span>{title}</span>
				<span className="text-xs opacity-70">{sentence}</span>
			</span>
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
			setDraft(answer.choices ?? null);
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

	if (denied) return null;
	if (status === null || draft === null) {
		return (
			<section id="audit-log" className="my-8 flex flex-col gap-4">
				<h2 className="text-xl font-bold">Audit log</h2>
				<p className="opacity-70">{said ?? "Reading the audit log's settings…"}</p>
			</section>
		);
	}

	const configuredNames = status.configured_choices ?? [];
	const configured = new Set<string>(configuredNames);
	const currentChoices: Choices = status.choices ?? NO_CHOICES;

	const save = async () => {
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
	};

	const applyPreset = (preset: string) => {
		const chosen = status.sets?.[preset];
		if (chosen === undefined) return;
		const next: Choices = { ...chosen };
		for (const name of configuredNames) {
			if (isChoiceName(name)) {
				next[name] = currentChoices[name];
			}
		}
		setDraft(next);
	};

	const dirty =
		draftEnabled !== status.enabled ||
		CHOICE_NAMES.some((name) => draft[name] !== currentChoices[name]);
	const stopped: string[] = [];
	if (status.enabled && !draftEnabled) stopped.push("the whole audit log");
	for (const name of CHOICE_NAMES) {
		if (currentChoices[name] && !draft[name]) stopped.push(choiceTitle(name));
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
				title="Record an audit log"
				sentence="Without it nothing is recorded at all."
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
						onClick={() => applyPreset(preset)}
					>
						{preset === "least" ? "Least" : preset === "standard" ? "Standard" : "Everything"}
					</button>
				))}
			</div>
			<div className="grid gap-4 md:grid-cols-2">
				<fieldset className="flex flex-col gap-2">
					<legend className="font-semibold">What gets an entry</legend>
					{KINDS.map(([name, title, sentence]) => (
						<Toggle
							key={name}
							title={title}
							sentence={sentence}
							on={draft[name]}
							disabled={busy || configured.has(name)}
							onChange={(next) => setDraft({ ...draft, [name]: next })}
						/>
					))}
				</fieldset>
				<fieldset className="flex flex-col gap-2">
					<legend className="font-semibold">What an entry holds</legend>
					{DETAILS.map(([name, title, sentence]) => (
						<Toggle
							key={name}
							title={title}
							sentence={sentence}
							on={draft[name]}
							disabled={busy || configured.has(name)}
							onChange={(next) => setDraft({ ...draft, [name]: next })}
						/>
					))}
				</fieldset>
			</div>
			<output className="block">{stoppedText}</output>
			<div className="flex items-center gap-2">
				<button
					type="button"
					className="btn btn-primary"
					disabled={busy || !dirty}
					onClick={() => void save()}
				>
					Save
				</button>
				{said !== null ? <p className="text-error">{said}</p> : null}
			</div>
		</section>
	);
}
