import { TextBox } from "@udl/ui";
import type { UIContext } from "@udl/ui-sdk";
import { useState } from "react";
import { messageOf } from "../json";
import { Markdown } from "../markdown";
import { Section } from "../sections";

/** What `<SpecCard>` is given: its text, what to call it, and how to save a new one. */
export interface SpecCardProps {
	readonly title: string;
	readonly spec: string;
	/** Save `text`; given nothing, the spec is read-only. */
	readonly onSave?: ((text: string) => Promise<void>) | undefined;
	/** Where the section is, for a page that links to it (29.14's contents list). */
	readonly id?: string | undefined;
	/** The page it is a section of, which remembers what was folded (29.14). */
	readonly page?: string | undefined;
	/** Where the spec is drawn, for links in its text (45.22). */
	readonly ctx?: UIContext | undefined;
	readonly project?: string | undefined;
	readonly repo?: string | undefined;
}

/**
 * A feature's or a task's spec (29.5): markdown, and — when it is the reader's to change — an
 * Edit that turns it into a box. A save that udl refuses says why and keeps what was typed.
 */
export function SpecCard({ title, spec, onSave, id, page, ctx, project, repo }: SpecCardProps) {
	const [editing, setEditing] = useState(false);
	const [text, setText] = useState(spec);
	const [busy, setBusy] = useState(false);
	const [error, setError] = useState<string | null>(null);
	const start = (): void => {
		setText(spec);
		setError(null);
		setEditing(true);
	};
	const save = async (): Promise<void> => {
		if (onSave === undefined || busy) {
			return;
		}
		setBusy(true);
		try {
			await onSave(text);
			setEditing(false);
			setError(null);
		} catch (failure) {
			setError(messageOf(failure));
		} finally {
			setBusy(false);
		}
	};
	return (
		<Section
			actions={
				onSave !== undefined && !editing ? (
					<button className="btn btn-xs btn-outline" onClick={start} type="button">
						Edit
					</button>
				) : null
			}
			id={id ?? ""}
			page={page ?? ""}
			title={title}
		>
			{error !== null && <p className="text-xs text-error">{error}</p>}
			{editing ? (
				<div className="flex flex-col gap-2">
					<TextBox
						aria-label={title}
						className="textarea textarea-bordered min-h-40 font-mono text-xs"
						onText={setText}
						onSend={() => {
							if (!busy && text !== spec) {
								void save();
							}
						}}
						value={text}
					/>
					<div className="flex gap-2">
						<button
							className="btn btn-xs btn-primary"
							disabled={busy || text === spec}
							onClick={() => {
								void save();
							}}
							type="button"
						>
							Save
						</button>
						<button
							className="btn btn-xs btn-ghost"
							onClick={() => {
								setEditing(false);
								setError(null);
							}}
							type="button"
						>
							Cancel
						</button>
					</div>
				</div>
			) : spec.trim() === "" ? (
				<p className="text-sm opacity-70">No spec yet.</p>
			) : (
				// (Its ###s are anchored, so the page's contents can link to them: 29.14.)
				<Markdown
					ctx={ctx}
					prefix={id === "spec" ? "spec" : undefined}
					project={project}
					repo={repo}
					text={spec}
				/>
			)}
		</Section>
	);
}
