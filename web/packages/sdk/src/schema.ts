/**
 * ----------
 * - schema -
 * ----------
 *
 * A JSON Schema, as a form: `fieldsOf(schema)` is a pure function from the schema udl hands out
 * (an operation's request, a plugin's settings) to an ordered list of fields — its type, the
 * widget that shows it, whether it is required, its default, its choices, its own fields when it
 * is an object, and the `x-udl-ui` hints udl wrote (ui_field). An unknown shape is the `json`
 * widget: a form never fails to draw because a schema surprised it.
 *
 * It reads the schema; it never validates a value. The API does that, and its answer's message
 * says what was wrong.
 */

import * as z from "zod/mini";
import type { JsonObject, JsonValue } from "./index";
import {
	anyJson,
	count,
	flag,
	jsonIfSent,
	onlyTexts,
	type Read,
	record,
	shape,
	textIfSent,
} from "./read";

/** How a form shows a field: what ui_field's `widget=` may say, and what a type means by default. */
export type FieldWidget =
	| "text"
	| "textarea"
	| "markdown"
	| "password"
	| "number"
	| "switch"
	| "select"
	| "multiselect"
	| "lines"
	| "path"
	| "url"
	| "datetime"
	| "duration"
	| "json"
	| "account"
	| "code";

/** Every field widget there is (a hint that names another is ignored, as udl ignores one). */
export const fieldWidgets: readonly FieldWidget[] = [
	"text",
	"textarea",
	"markdown",
	"password",
	"number",
	"switch",
	"select",
	"multiselect",
	"lines",
	"path",
	"url",
	"datetime",
	"duration",
	"json",
	"account",
	"code",
];

/** One of a select's choices. */
export interface FieldOption {
	readonly value: JsonValue;
	/** What the choice says (its text, or its JSON). */
	readonly label: string;
}

/** A field of a form, as its schema says it. */
export interface FieldSpec {
	/** Its key in the value (the property's name). */
	readonly name: string;
	/** Where it is: `["options", "label"]` for a field of an object's. */
	readonly path: readonly string[];
	/** What it is called (`x-udl-ui.label`, the schema's title, or its name). */
	readonly label: string;
	/** What it is for (its description or help), when it says. */
	readonly help?: string;
	/** What to show in an empty box, when it says. */
	readonly placeholder?: string;
	/** The widget that shows it (udl's own; a plugin's own is `asked`). */
	readonly widget: FieldWidget;
	/** The widget name the schema asks for, when it is not one of udl's own: a UI plugin may have
	 * one of that name (24.7's `fieldWidgets`), and then it draws the field. */
	readonly asked?: string;
	/** Whether the value must have it. */
	readonly required: boolean;
	/** What it is when nothing is given. */
	readonly default?: JsonValue;
	/** Its choices, when it is a select. */
	readonly options?: readonly FieldOption[];
	/** Its own fields, when it is an object (the form shows them instead of one box). */
	readonly fields?: readonly FieldSpec[];
	/** What its items are, when it is a list (their widget, and their choices). */
	readonly items?: FieldSpec;
	/** Whether it sits in the form's advanced section. */
	readonly advanced: boolean;
	/** The ways of connecting this field is shown for, when it names them. */
	readonly methods?: readonly string[];
	/** Whether udl fills it itself, so it is on no form. */
	readonly filled?: boolean;
	/** Where it sits (the lowest first): `x-udl-ui.order`, else the schema's own order. */
	readonly order: number;
	/** Whether it is a secret (write-only: never shown back). */
	readonly writeOnly: boolean;
}

/** What udl's own hints on a field say (`x-udl-ui`). */
const Hints = shape({
	label: textIfSent,
	help: textIfSent,
	placeholder: textIfSent,
	widget: textIfSent,
	methods: onlyTexts,
	advanced: flag,
	filled: flag,
	order: count,
});

/** An object of a schema, kept as it came, or nothing. */
const objectIfSent = z.catch(z.optional(z.custom<JsonObject>(isJsonObject)), undefined);

/** A list of a schema's, kept as it came, or nothing. */
const listIfSent = z.catch(z.optional(z.array(anyJson)), undefined);

/** What a form reads of a JSON Schema: a property's, or a whole object's. */
const Schema = shape({
	type: textIfSent,
	format: textIfSent,
	title: textIfSent,
	description: textIfSent,
	writeOnly: flag,
	default: jsonIfSent,
	enum: listIfSent,
	items: objectIfSent,
	properties: record(anyJson),
	required: listIfSent,
	anyOf: listIfSent,
	oneOf: listIfSent,
	"x-udl-ui": Hints,
});
type Schema = Read<typeof Schema>;

/** Whether a value is a JSON object (not an array, not null). */
export function isJsonObject(value: unknown): value is Readonly<Record<string, JsonValue>> {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function isWidget(value: string): value is FieldWidget {
	return (fieldWidgets as readonly string[]).includes(value);
}

/** What a choice says: its text, or the JSON of anything else. */
function labelOf(value: JsonValue): string {
	return typeof value === "string" ? value : JSON.stringify(value);
}

/**
 * A field's schema with the `anyOf`/`oneOf` pydantic writes for `T | None` taken off: the one
 * branch that is not `null`. Anything else (a real union) stays as it is — a box of JSON.
 */
function effective(property: Schema): Schema {
	for (const key of ["anyOf", "oneOf"] as const) {
		const branches = property[key];
		if (branches === undefined || branches.length !== 2) {
			continue;
		}
		const [left, right] = branches;
		const isNull = (branch: JsonValue | undefined): boolean =>
			isJsonObject(branch) && (branch.type === "null" || branch.const === null);
		if (isNull(right) && isJsonObject(left)) {
			return Schema.parse(left);
		}
		if (isNull(left) && isJsonObject(right)) {
			return Schema.parse(right);
		}
	}
	return property;
}

/** The widget a field's type and format mean, when nothing says otherwise. */
function widgetOf(property: Schema): FieldWidget {
	if (property.writeOnly) {
		return "password";
	}
	switch (property.format) {
		case "date-time":
			return "datetime";
		case "uri":
		case "url":
			return "url";
		case "password":
			return "password";
		case "duration":
			return "duration";
		case "markdown":
			return "markdown";
	}
	if (property.enum !== undefined) {
		return "select";
	}
	if (property.type === "array") {
		// (pydantic writes `list[Literal[...]]`'s enum under `items`: that is a multiselect. A
		// list of words is typed one on each line, 45.44.)
		const items = Schema.parse(property.items);
		if (items.enum !== undefined) {
			return "multiselect";
		}
		return items.type === "string" ? "lines" : "json";
	}
	switch (property.type) {
		case "boolean":
			return "switch";
		case "integer":
		case "number":
			return "number";
		case "string":
			return "text";
		default:
			// (An object, an array, a union: a box of JSON, unless the schema says its own fields.)
			return "json";
	}
}

/** A field, from its property's schema. */
function fieldOf(
	name: string,
	path: readonly string[],
	property: Schema,
	index: number,
	required: boolean,
): FieldSpec {
	const hints = property["x-udl-ui"];
	// (What the schema says, with `T | None`'s anyOf taken off: a nullable field is its type's.)
	const said = effective(property);
	const own = fieldsIn(said, path);
	const item = said.items === undefined ? undefined : Schema.parse(said.items);
	const choices = said.enum ?? item?.enum;
	const help = hints.help ?? said.description;
	const { placeholder, methods, widget: asked } = hints;
	return {
		name,
		path,
		label: hints.label ?? said.title ?? name,
		...(help === undefined ? {} : { help }),
		...(placeholder === undefined ? {} : { placeholder }),
		widget: asked !== undefined && isWidget(asked) ? asked : widgetOf(said),
		...(asked === undefined || isWidget(asked) ? {} : { asked }),
		required,
		...(said.default === undefined ? {} : { default: said.default }),
		...(choices === undefined
			? {}
			: { options: choices.map((value) => ({ value, label: labelOf(value) })) }),
		...(own.length === 0 ? {} : { fields: own }),
		...(item === undefined ? {} : { items: fieldOf(name, path, item, index, required) }),
		advanced: hints.advanced,
		...(methods.length === 0 ? {} : { methods }),
		filled: hints.filled,
		order: hints.order ?? index,
		writeOnly: said.writeOnly,
	};
}

/**
 * The fields of the form `schema` draws: its properties, in `x-udl-ui.order`'s order (then the
 * schema's own), each with what its type and hints say. A schema that is not an object with
 * properties has no fields (and no error).
 */
export function fieldsOf(schema: JsonValue, at: readonly string[] = []): readonly FieldSpec[] {
	return fieldsIn(Schema.parse(schema), at);
}

/** The fields of an object's schema that has been read. */
function fieldsIn(schema: Schema, at: readonly string[]): readonly FieldSpec[] {
	const required = new Set((schema.required ?? []).map((name) => String(name)));
	const found = Object.entries(schema.properties).map(([name, property], index) =>
		fieldOf(name, [...at, name], Schema.parse(property), index, required.has(name)),
	);
	// (A stable sort: a field without an order keeps its declared place, and one with an order
	// sits at it — two fields of the same order keep the schema's.)
	return found.sort((left, right) => left.order - right.order);
}

/** The thing a JSON Pointer (`#/components/schemas/X`) points at in `root`, when it is there. */
function pointedAt(root: JsonValue, pointer: string): JsonValue | undefined {
	let found: JsonValue | undefined = root;
	for (const part of pointer.replace(/^#\//, "").split("/")) {
		if (!isJsonObject(found)) {
			return undefined;
		}
		found = found[part.replaceAll("~1", "/").replaceAll("~0", "~")];
	}
	return found;
}

/**
 * `schema` with its `$ref`s into `root` (an OpenAPI document's `#/components/schemas/X`, or its
 * `#/$defs/X`) replaced by what they point at, so a form can read it: a reference it cannot
 * follow — or one that refers to itself, a filter tree — is an empty schema, which draws a box of
 * JSON rather than a page that never ends.
 */
export function resolveRefs(schema: JsonValue, root: JsonValue = schema): JsonValue {
	const resolve = (node: JsonValue, seen: readonly string[]): JsonValue => {
		if (Array.isArray(node)) {
			return node.map((item) => resolve(item, seen));
		}
		if (!isJsonObject(node)) {
			return node;
		}
		const reference = node.$ref;
		if (typeof reference === "string" && reference.startsWith("#/")) {
			// (A field's own keywords sit next to its `$ref` — its description, default and
			// `x-udl-ui` — and they are the field's: they win over the definition's.)
			const siblings = Object.fromEntries(
				Object.entries(node)
					.filter(([name]) => name !== "$ref")
					.map(([name, value]) => [name, resolve(value, seen)]),
			);
			const target = pointedAt(root, reference);
			if (target === undefined || seen.includes(reference)) {
				return siblings;
			}
			const found = resolve(target, [...seen, reference]);
			return isJsonObject(found) ? { ...found, ...siblings } : found;
		}
		return Object.fromEntries(
			Object.entries(node)
				.filter(([name]) => name !== "$ref")
				.map(([name, value]) => [name, resolve(value, seen)]),
		);
	};
	return resolve(schema, []);
}

/** The value at `path` in `value`, when it is there. */
export function valueAt(value: JsonValue, path: readonly string[]): JsonValue | undefined {
	let found: JsonValue | undefined = value;
	for (const name of path) {
		if (!isJsonObject(found)) {
			return undefined;
		}
		found = found[name];
	}
	return found;
}

/** `value` with `path` set to `set` (the objects on the way made where they are not there). */
export function withValue(value: JsonValue, path: readonly string[], set: JsonValue): JsonValue {
	const [name, ...rest] = path;
	if (name === undefined) {
		return set;
	}
	const object = isJsonObject(value) ? value : {};
	const current = object[name];
	const next = rest.length === 0 ? set : withValue(current ?? {}, rest, set);
	return { ...object, [name]: next };
}

/** `value` with `path` taken out (a cleared field is not sent as null). */
export function withoutValue(value: JsonValue, path: readonly string[]): JsonValue {
	const [name, ...rest] = path;
	if (name === undefined) {
		return value;
	}
	if (!isJsonObject(value) || !(name in value)) {
		return value;
	}
	if (rest.length === 0) {
		const { [name]: _removed, ...others } = value;
		return others;
	}
	return { ...value, [name]: withoutValue(value[name] ?? {}, rest) };
}

/** What a plugin's own widget for a field is given (a manifest's `fieldWidgets`). */
export interface FieldWidgetProps {
	readonly field: FieldSpec;
	readonly value: JsonValue | undefined;
	readonly onChange: (value: JsonValue) => void;
	/** The field was cleared: take it out of the value, rather than send it as null. */
	readonly onClear: () => void;
	readonly disabled: boolean;
	readonly invalid: boolean;
}
