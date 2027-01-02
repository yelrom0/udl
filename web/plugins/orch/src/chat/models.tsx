import { useEffect, useId, useRef, useState } from "react";
import type { ChatModelGroup } from "../model";
import {
	type ChatModelsState,
	type ChatPick,
	offered,
	samePick,
	usedPicks,
} from "../stores/chatModels";
import { workspaceHref } from "../workspace";

/** How many rows of a group are drawn: OpenRouter alone has 460 models, and a search finds them. */
const ROWS = 50;

/** One row: what it names, and what stands beside it. */
interface Row {
	readonly pick: ChatPick;
	readonly name: string;
	readonly beside: string;
}

/** A group of rows, and how many of its rows aren't drawn. */
interface Section {
	readonly title: string;
	readonly rows: readonly Row[];
	readonly more: number;
}

/** What a person calls a machine. */
function machineOf(host: string): string {
	return host === "local" ? "udl's own machine" : host;
}

/** What stands beside a choice: its plan and machine, or what it costs. */
function besideOf(group: ChatModelGroup, costs: boolean | null): string {
	if (group.kind === "service") {
		return costs === null ? "" : costs ? "costs per use" : "free";
	}
	// (A program that is signed in with a key instead of a plan costs per use too.)
	return [group.plan, machineOf(group.host), costs === true ? "costs per use" : ""]
		.filter((one) => one !== "")
		.join(" · ");
}

/** Every choice of `group`, as rows. */
function rowsOf(group: ChatModelGroup): Row[] {
	return group.choices.map((choice) => ({
		pick: {
			runner: group.runner,
			host: group.host,
			provider: choice.providers[0] ?? "",
			model: choice.model,
		},
		// (A model of a program is said with the program: two of them may have the same one.)
		name:
			group.kind === "service" || choice.model === ""
				? choice.name
				: `${group.title} · ${choice.name}`,
		beside: besideOf(group, choice.costs_money),
	}));
}

/** The rows that have every word of `search`, as groups, each cut to what can be looked over. */
function sectionsOf(groups: readonly ChatModelGroup[], search: string): Section[] {
	const words = search.toLowerCase().split(/\s+/).filter(Boolean);
	const ready = groups.filter((one) => one.ready);
	const section = (title: string, rows: readonly Row[]): Section => {
		const found = rows.filter((row) => {
			const said = `${title} ${row.name} ${row.pick.model} ${row.beside}`.toLowerCase();
			return words.every((word) => said.includes(word));
		});
		return { title, rows: found.slice(0, ROWS), more: Math.max(0, found.length - ROWS) };
	};
	const last = usedPicks().flatMap((pick) => {
		const found = offered(ready, pick);
		if (found === null) {
			return [];
		}
		const row = rowsOf({ ...found.group, choices: [found.choice] })[0];
		return row === undefined ? [] : [{ ...row, pick }];
	});
	const of = (kind: ChatModelGroup["kind"]) => ready.filter((one) => one.kind === kind);
	return [
		// (A search looks through everything, so what was used last would be there twice.)
		...(words.length === 0 ? [section("Used last", last)] : []),
		section("With your subscription", of("subscription").flatMap(rowsOf)),
		...of("service").map((group) => section(group.title, rowsOf(group))),
		section("Other programs", of("program").flatMap(rowsOf)),
	].filter((one) => one.rows.length > 0);
}

/** What the button says of `pick`. */
function saidOf(
	state: ChatModelsState,
	pick: ChatPick | null,
): { readonly name: string; readonly beside: string } {
	if (pick === null) {
		return {
			name: state.loaded ? "Choose a model" : "Looking for models…",
			beside: "",
		};
	}
	const found = offered(state.groups, pick);
	const row = found === null ? undefined : rowsOf({ ...found.group, choices: [found.choice] })[0];
	if (found === null || row === undefined) {
		return { name: pick.model || pick.runner, beside: pick.provider || machineOf(pick.host) };
	}
	return {
		name: row.name,
		beside: [found.group.kind === "service" ? found.group.title : "", row.beside]
			.filter((one) => one !== "")
			.join(" · "),
	};
}

/** What the picker is given. */
export interface ModelPickerProps {
	readonly state: ChatModelsState & { readonly refresh: () => Promise<void> };
	/** What is chosen now. */
	readonly value: ChatPick | null;
	onPick(pick: ChatPick): void;
}

/**
 * What a chat is started with (45.66): a button that says what is chosen, and a list that opens
 * under it with a search box. Claude Code and Codex with a person's subscription come first, then
 * the models of each AI service. The side panel's chat and the comment box's use the same one.
 */
export function ModelPicker({ state, value, onPick }: ModelPickerProps) {
	const [open, setOpen] = useState(false);
	const [search, setSearch] = useState("");
	const [at, setAt] = useState(0);
	const [asking, setAsking] = useState(false);
	const button = useRef<HTMLButtonElement>(null);
	const box = useRef<HTMLDivElement>(null);
	const id = useId();

	const sections = open ? sectionsOf(state.groups, search) : [];
	const rows = sections.flatMap((one) => one.rows);
	const active = Math.min(at, rows.length - 1);
	const waiting = state.groups.filter((one) => !one.ready);
	const said = saidOf(state, value);
	const through = offered(state.groups, value)?.choice.providers ?? [];

	// (The row the keys are on stays in view: the list is longer than its box.)
	useEffect(() => {
		if (open && active >= 0) {
			box.current?.querySelector(`[data-row="${active}"]`)?.scrollIntoView?.({ block: "nearest" });
		}
	}, [open, active]);

	const close = (): void => {
		setOpen(false);
		setSearch("");
		setAt(0);
		button.current?.focus();
	};

	const pick = (row: Row | undefined): void => {
		if (row !== undefined) {
			onPick(row.pick);
			close();
		}
	};

	const askAgain = async (): Promise<void> => {
		setAsking(true);
		try {
			await state.refresh();
		} finally {
			setAsking(false);
		}
	};

	let row = -1;
	return (
		// biome-ignore lint/a11y/noStaticElementInteractions: it only hears that the focus left.
		<div
			className="relative flex min-w-0 flex-col gap-1"
			onBlur={(event) => {
				if (
					open &&
					event.relatedTarget !== null &&
					!event.currentTarget.contains(event.relatedTarget)
				) {
					setOpen(false);
					setSearch("");
				}
			}}
		>
			<button
				aria-controls={open ? `${id}-list` : undefined}
				aria-expanded={open}
				aria-label={`Model: ${said.name}`}
				className="btn btn-outline btn-sm h-auto min-h-8 w-full min-w-0 justify-between gap-2 py-1 font-normal"
				onClick={() => {
					if (open) close();
					else setOpen(true);
				}}
				ref={button}
				type="button"
			>
				<span className="flex min-w-0 flex-col items-start text-left">
					<span className="max-w-full break-words">{said.name}</span>
					{said.beside !== "" && <span className="text-xs opacity-70">{said.beside}</span>}
				</span>
				<span aria-hidden="true">{open ? "▴" : "▾"}</span>
			</button>
			{value !== null && through.length > 1 && (
				<label className="flex items-center gap-1 text-xs">
					Through
					<select
						aria-label="Through"
						className="select select-bordered select-xs min-w-0"
						onChange={(event) => onPick({ ...value, provider: event.target.value })}
						value={value.provider}
					>
						{through.map((one) => (
							<option key={one} value={one}>
								{one}
							</option>
						))}
					</select>
				</label>
			)}
			{open && (
				<div className="flex flex-col gap-2 rounded-box border border-base-content/20 bg-base-100 p-2 shadow">
					<input
						aria-activedescendant={active >= 0 ? `${id}-${active}` : undefined}
						aria-autocomplete="list"
						aria-controls={`${id}-list`}
						aria-expanded="true"
						aria-label="Search the models"
						// biome-ignore lint/a11y/noAutofocus: a person opened the list to choose from it.
						autoFocus
						className="input input-bordered input-sm w-full"
						onChange={(event) => {
							setSearch(event.target.value);
							setAt(0);
						}}
						onKeyDown={(event) => {
							if (event.key === "ArrowDown") {
								event.preventDefault();
								setAt(Math.min(active + 1, rows.length - 1));
							} else if (event.key === "ArrowUp") {
								event.preventDefault();
								setAt(Math.max(active - 1, 0));
							} else if (event.key === "Enter") {
								// (Not the form's: it would start the chat.)
								event.preventDefault();
								pick(rows[active]);
							} else if (event.key === "Escape") {
								event.preventDefault();
								event.stopPropagation();
								close();
							}
						}}
						placeholder="Search"
						role="combobox"
						value={search}
					/>
					<div
						aria-label="Models"
						className="flex max-h-72 flex-col gap-2 overflow-y-auto"
						id={`${id}-list`}
						ref={box}
						role="listbox"
						tabIndex={-1}
					>
						{sections.map((section) => (
							// biome-ignore lint/a11y/useSemanticElements: a fieldset isn't a listbox's group.
							<div aria-label={section.title} key={section.title} role="group">
								<p aria-hidden="true" className="px-2 text-xs font-semibold opacity-70">
									{section.title}
								</p>
								{section.rows.map((one) => {
									row += 1;
									const here = row;
									return (
										// biome-ignore lint/a11y/useKeyWithClickEvents: the search box has the keys.
										<div
											aria-selected={samePick(one.pick, value)}
											className={`flex cursor-pointer flex-wrap items-baseline justify-between gap-x-2 rounded px-2 py-1 ${
												here === active ? "bg-base-300" : "hover:bg-base-200"
											}`}
											data-row={here}
											id={`${id}-${here}`}
											key={`${one.pick.runner} ${one.pick.host} ${one.pick.provider} ${one.pick.model}`}
											onClick={() => pick(one)}
											role="option"
											tabIndex={-1}
										>
											<span className="min-w-0 break-words">{one.name}</span>
											<span className="text-xs opacity-70">{one.beside}</span>
										</div>
									);
								})}
								{section.more > 0 && (
									<p className="px-2 py-1 text-xs opacity-70">
										{`${section.more} more: search for the one you want.`}
									</p>
								)}
							</div>
						))}
					</div>
					{rows.length === 0 && (
						<output className="px-2 text-xs opacity-70">
							{!state.loaded
								? "Asking your machines and services…"
								: search === ""
									? "There is nothing to choose yet."
									: "Nothing has those words."}
						</output>
					)}
					{waiting.map((group) => (
						<p
							className="flex flex-wrap items-baseline gap-x-2 px-2 text-xs"
							key={`${group.runner} ${group.host}`}
						>
							<span className="opacity-70">{group.problem}</span>
							{group.sign_in && (
								<a className="link" href={workspaceHref("/ui/p/orch/")}>
									{`Sign in to ${group.title}`}
								</a>
							)}
						</p>
					))}
					{state.error !== null && (
						<p className="px-2 text-xs text-error" role="alert">
							{state.error}
						</p>
					)}
					{state.problems.map((problem) => (
						<p className="px-2 text-xs opacity-70" key={problem}>
							{problem}
						</p>
					))}
					<button
						className="btn btn-ghost btn-xs self-start"
						disabled={asking}
						onClick={() => void askAgain()}
						type="button"
					>
						{asking ? "Looking…" : "Look again"}
					</button>
				</div>
			)}
		</div>
	);
}
