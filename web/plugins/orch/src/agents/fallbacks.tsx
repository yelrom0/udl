import { useState } from "react";
import type { RunnerModel } from "../model";

/** What the fallback list is given: the models the runner offers, the agent's first choice,
 * the ordered fallbacks, and where to put a change. */
export interface FallbackListProps {
	readonly models: readonly RunnerModel[];
	readonly primary: string;
	readonly value: readonly string[];
	readonly onChange: (next: readonly string[]) => void;
}

/** The fallbacks after adding `model`: once, and never the first choice. */
export function addedFallback(
	current: readonly string[],
	model: string,
	primary: string,
): readonly string[] {
	if (model === "" || model === primary || current.includes(model)) {
		return current;
	}
	return [...current, model];
}

/** The fallbacks with the one at `at` moved by `by` places (clamped to the list). */
export function movedFallback(
	current: readonly string[],
	at: number,
	by: number,
): readonly string[] {
	const to = at + by;
	if (at < 0 || at >= current.length || to < 0 || to >= current.length) {
		return current;
	}
	const next = [...current];
	const [one] = next.splice(at, 1);
	if (one === undefined) {
		return current;
	}
	next.splice(to, 0, one);
	return next;
}

/** The fallbacks with `dragged` dropped on `onto`. */
export function droppedFallback(
	current: readonly string[],
	dragged: string,
	onto: string,
): readonly string[] {
	const from = current.indexOf(dragged);
	const to = current.indexOf(onto);
	if (from < 0 || to < 0 || from === to) {
		return current;
	}
	const next = current.filter((one) => one !== dragged);
	next.splice(to, 0, dragged);
	return next;
}

/**
 * An agent's fallback models (44.2): an ordered list picked from what its runner offers, with
 * the first choice left out and no model twice. A model is added from the runner's list, moved
 * by drag or by its up and down buttons, and removed one at a time.
 */
export function FallbackList({ models, primary, value, onChange }: FallbackListProps) {
	const [chosen, setChosen] = useState("");
	const [dragged, setDragged] = useState<string | null>(null);
	const available = models.filter((one) => one.id !== primary && !value.includes(one.id));
	const add = (): void => {
		const next = addedFallback(value, chosen, primary);
		if (next !== value) {
			onChange(next);
		}
		setChosen("");
	};
	const move = (at: number, by: number): void => {
		onChange(movedFallback(value, at, by));
	};
	return (
		<fieldset className="flex flex-col gap-1 text-xs sm:col-span-2">
			<legend>Fallback models</legend>
			{value.length > 0 && (
				<ol aria-label="Fallbacks in order" className="flex flex-col gap-1">
					{value.map((model, at) => (
						<li
							aria-label={model}
							className="flex items-center gap-2 rounded-md border border-base-content/10 p-1"
							draggable
							key={model}
							onDragEnd={() => {
								setDragged(null);
							}}
							onDragOver={(event) => {
								event.preventDefault();
							}}
							onDragStart={() => {
								setDragged(model);
							}}
							onDrop={(event) => {
								event.preventDefault();
								if (dragged !== null) {
									onChange(droppedFallback(value, dragged, model));
								}
								setDragged(null);
							}}
						>
							<span className="min-w-0 flex-1 truncate font-mono">{model}</span>
							<button
								aria-label={`Move ${model} up`}
								className="btn btn-xs btn-ghost"
								disabled={at === 0}
								onClick={() => {
									move(at, -1);
								}}
								onKeyDown={(event) => {
									if (event.key === "Enter" || event.key === " " || event.key === "ArrowUp") {
										event.preventDefault();
										move(at, -1);
									}
								}}
								type="button"
							>
								↑
							</button>
							<button
								aria-label={`Move ${model} down`}
								className="btn btn-xs btn-ghost"
								disabled={at === value.length - 1}
								onClick={() => {
									move(at, 1);
								}}
								onKeyDown={(event) => {
									if (
										event.key === "Enter" ||
										event.key === " " ||
										event.key === "ArrowDown"
									) {
										event.preventDefault();
										move(at, 1);
									}
								}}
								type="button"
							>
								↓
							</button>
							<button
								aria-label={`Remove ${model}`}
								className="btn btn-xs btn-ghost"
								onClick={() => {
									onChange(value.filter((one) => one !== model));
								}}
								type="button"
							>
								Remove
							</button>
						</li>
					))}
				</ol>
			)}
			<div className="flex flex-wrap items-end gap-2">
				<label className="flex items-center gap-2 text-xs">
					Add a fallback model
					<select
						aria-label="Fallback models"
						className="select select-bordered select-sm"
						disabled={available.length === 0}
						onChange={(event) => {
							setChosen(event.target.value);
							const next = addedFallback(value, event.target.value, primary);
							if (next !== value) {
								onChange(next);
							}
						}}
						value={chosen}
					>
						<option value="">Choose a model…</option>
						{available.map((one) => (
							<option key={one.id} value={one.id}>
								{one.name === "" ? one.id : one.name}
							</option>
						))}
					</select>
				</label>
				<button
					className="btn btn-xs btn-outline"
					disabled={chosen === ""}
					onClick={add}
					type="button"
				>
					Add fallback
				</button>
			</div>
		</fieldset>
	);
}
