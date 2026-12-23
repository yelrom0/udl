/**
 * ----------------
 * - workspace.tsx -
 * ----------------
 *
 * The `workspace` widget (32.10): a field that names a hub workspace starts at the person's
 * default workspace, chosen from their memberships; a hub admin or the API key types one,
 * starting at `default` and may leave it empty for the whole hub. A list that runs on open
 * sends that start value.
 */

import {
	type FieldSpec,
	type FieldWidgetProps,
	fieldsOf,
	isJsonObject,
	type JsonObject,
	type JsonValue,
	withValue,
} from "@udl/ui-sdk";
import type { Viewer } from "../people/store";
import { usePeople } from "../people/store";

/** What a workspace field starts at for `viewer`. */
export function workspaceStart(
	viewer: Viewer,
	hubAdmin: boolean,
	defaultWorkspace: string | null,
	memberships: readonly string[],
): string {
	if (viewer === "person" && !hubAdmin) {
		if (defaultWorkspace !== null && memberships.includes(defaultWorkspace)) {
			return defaultWorkspace;
		}
		return memberships[0] ?? "";
	}
	return "default";
}

/** The workspace fields' start values, from the signed-in person's account. */
export function useWorkspaceStart(): string {
	const viewer = usePeople((state) => state.viewer);
	const hubAdmin = usePeople((state) => state.hubAdmin);
	const defaultWorkspace = usePeople((state) => state.defaultWorkspace);
	const memberships = usePeople((state) => state.memberships);
	return workspaceStart(viewer, hubAdmin, defaultWorkspace, memberships);
}

/** A request's initial values: every `workspace` field at `start`. */
export function workspaceValues(schema: JsonValue, start: string): JsonObject {
	if (start === "") {
		return {};
	}
	let value: JsonValue = {};
	const fill = (fields: readonly FieldSpec[]): void => {
		for (const field of fields) {
			if (field.asked === "workspace") {
				value = withValue(value, field.path, start);
			}
			if (field.fields !== undefined) {
				fill(field.fields);
			}
		}
	};
	fill(fieldsOf(schema));
	return isJsonObject(value) ? value : {};
}

/** The `workspace` field widget. */
export function WorkspaceField(props: FieldWidgetProps) {
	const viewer = usePeople((state) => state.viewer);
	const hubAdmin = usePeople((state) => state.hubAdmin);
	const defaultWorkspace = usePeople((state) => state.defaultWorkspace);
	const memberships = usePeople((state) => state.memberships);
	const text = typeof props.value === "string" ? props.value : "";
	const invalid = props.invalid ? " input-error" : "";
	if (viewer === "person" && !hubAdmin) {
		const start = workspaceStart(viewer, hubAdmin, defaultWorkspace, memberships);
		const chosen = memberships.includes(text) ? text : start;
		return (
			<select
				aria-label={props.field.label}
				className={`select w-full${props.invalid ? " select-error" : ""}`}
				value={chosen}
				disabled={props.disabled}
				onChange={(event) => props.onChange(event.target.value)}
			>
				{memberships.map((workspace) => (
					<option key={workspace} value={workspace}>
						{workspace}
					</option>
				))}
			</select>
		);
	}
	return (
		<input
			type="text"
			aria-label={props.field.label}
			className={`input w-full${invalid}`}
			value={text}
			placeholder={props.field.placeholder ?? "all workspaces"}
			disabled={props.disabled}
			onChange={(event) => {
				const next = event.target.value;
				if (next === "") {
					props.onClear();
				} else {
					props.onChange(next);
				}
			}}
		/>
	);
}
