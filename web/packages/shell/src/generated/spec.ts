/**
 * ----------
 * - spec.ts -
 * ----------
 *
 * What `GET /ui/generated.json` answers (24.3), as the page reads it: every plugin's operations
 * with the view each opens in and the schemas its form and table are drawn from, its settings
 * form, how its accounts connect, and the event types it publishes. udl's own operations are
 * under the pseudo-plugin `udl`.
 *
 * It is not the OpenAPI document (it is the page's own, and it is only what a page needs), so
 * its schemas are written here, and `generatedUI()` checks what udl answered before a page draws
 * it: a field the page does not understand is a page that does not open.
 */

import { type Answer, anyJson, flag, jsonIfSent, text } from "@udl/ui-sdk/read";
import * as z from "zod/mini";

/** Which view an operation opens in (`auto` is already resolved by udl). */
export const VIEWS = ["list", "detail", "form", "action"] as const;
export type View = (typeof VIEWS)[number];

/** What an operation does to the world (the API's `OperationHints`). */
const GeneratedHints = z.object({
	read_only: z.boolean(),
	destructive: z.boolean(),
	idempotent: z.boolean(),
	open_world: z.boolean(),
	admin: z.boolean(),
	mcp: z.boolean(),
});
export type GeneratedHints = Answer<typeof GeneratedHints>;

/** How the page shows an operation (the API's `UISpec`, with `view` resolved). */
const GeneratedUISpec = z.object({
	group: z.nullable(z.string()),
	order: z.number(),
	view: z.enum(VIEWS),
	icon: z.nullable(z.string()),
	hidden: z.boolean(),
	/** A request field that must equal a named thing before the button enables. */
	confirm_field: z.nullable(z.string()),
});
export type GeneratedUISpec = Answer<typeof GeneratedUISpec>;

/** One operation, as the page draws it. */
const GeneratedOperation = z.object({
	/** Its name (the API's operationId). */
	name: z.string(),
	title: z.string(),
	summary: z.string(),
	description: z.string(),
	hints: GeneratedHints,
	ui: GeneratedUISpec,
	/** Its route's method and path (`null` for udl's own: the page names those by operation). */
	method: z.nullable(z.string()),
	path: z.nullable(z.string()),
	/** Its request's JSON Schema, `$defs` inlined: the form is drawn from it. */
	request_schema: anyJson,
	/** Its response's JSON Schema, `$defs` inlined: the table is drawn from it. */
	response_schema: anyJson,
});
export type GeneratedOperation = Answer<typeof GeneratedOperation>;

/** A plugin's settings, as a form. */
const GeneratedForm = z.object({
	json_schema: anyJson,
	/** The fields only the config file sets. */
	read_only: z.array(z.string()),
	/** The fields the secret store keeps. */
	secret: z.array(z.string()),
});
export type GeneratedForm = Answer<typeof GeneratedForm>;

/** How an integration's accounts connect. */
const GeneratedAccounts = z.object({
	/** How they connect, the usual first (`oauth`, `tokens`, `none`). */
	connect: z.array(z.string()),
	/** What an account may be connected for, the default first. */
	access_levels: z.array(z.string()),
	options_schema: anyJson,
	/** The tokens an account is connected with, as a schema (absent or empty: it takes none, or
	 * udl does not say which, and the form takes their names and values as text). */
	tokens_schema: jsonIfSent,
});
export type GeneratedAccounts = Answer<typeof GeneratedAccounts>;

/** One plugin's page. */
const GeneratedPlugin = z.object({
	name: z.string(),
	/** Its kind (its entry point group), `null` for `udl`. */
	kind: z.nullable(z.string()),
	title: z.string(),
	summary: text,
	/** Whether it brings a UI plugin of its own (which the shell loads instead). */
	has_ui_plugin: flag,
	operations: z.array(GeneratedOperation),
	settings: z.nullable(GeneratedForm),
	accounts: z.nullable(GeneratedAccounts),
	/** The event types it publishes. */
	event_types: z.array(z.string()),
	/** What its UI plugin's guidance names that it has not (24.7): said, never fatal. */
	problems: z.optional(z.array(z.string())),
	/** The permission area whose rule lets a person see this page (`null`: everybody may open
	 * it; absent: the plugin's own name). */
	area: z.optional(z.nullable(z.string())),
	/** Whether a person needs the area's `<area>.read` permission (the default) or its
	 * `<area>.admin` permission to see this page. */
	needs: z.optional(z.enum(["read", "admin"])),
	/** Where its drawer entry sits: the main menu (the default) or the Settings list (45.7). */
	section: z.optional(z.enum(["main", "settings"])),
	/** The record kinds its generated page follows live (45.30). */
	kinds: z.optional(z.array(z.string())),
});
export type GeneratedPlugin = Answer<typeof GeneratedPlugin>;

/** Everything the page generates from: udl's own operations, then each plugin's. */
const GeneratedUI = z.object({ plugins: z.array(GeneratedPlugin) });
export type GeneratedUI = Answer<typeof GeneratedUI>;

/** What udl answered, when it is a generated UI (`null` when it is something else). */
export function generatedUI(value: unknown): GeneratedUI | null {
	const read = z.safeParse(GeneratedUI, value);
	return read.success ? read.data : null;
}

/** The plugin `name`'s page, or `undefined` when udl lists none of that name. */
export function pluginNamed(ui: GeneratedUI, name: string): GeneratedPlugin | undefined {
	return ui.plugins.find((plugin) => plugin.name === name);
}

/**
 * The operations a page shows: not the hidden ones, in their groups.
 *
 * `groupOrder` is the order the page's guidance asks for (`Mail` before `Drafts`, 24.7): a group
 * it does not name comes after, by name.
 */
export function groupsOf(
	plugin: GeneratedPlugin,
	groupOrder: readonly string[] = [],
): readonly OperationGroup[] {
	const shown = plugin.operations.filter((operation) => !operation.ui.hidden);
	const groups = new Map<string | null, GeneratedOperation[]>();
	for (const operation of shown) {
		const group = groups.get(operation.ui.group);
		if (group === undefined) {
			groups.set(operation.ui.group, [operation]);
		} else {
			group.push(operation);
		}
	}
	// (The ungrouped operations first — a plugin's own, before a group's — then the groups by
	// name; each in `order`, then by title, as the card says.)
	// (A group the guidance does not name comes after the ones it does, by name.)
	const asked = (name: string): number => {
		const at = groupOrder.indexOf(name);
		return at === -1 ? groupOrder.length : at;
	};
	const ordered = [...groups.entries()].sort(([left], [right]) => {
		if (left === right) return 0;
		if (left === null) return -1;
		if (right === null) return 1;
		return asked(left) - asked(right) || left.localeCompare(right);
	});
	return ordered.map(([group, operations]) => ({
		group,
		operations: [...operations].sort(
			(left, right) => left.ui.order - right.ui.order || left.title.localeCompare(right.title),
		),
	}));
}

/** The operations of one heading (`null` for the ungrouped ones). */
export interface OperationGroup {
	readonly group: string | null;
	readonly operations: readonly GeneratedOperation[];
}

/** The tabs a plugin's page has, in the order the card lists them, each only when it has
 * something to show. */
export function tabsOf(plugin: GeneratedPlugin): readonly Tab[] {
	const tabs: Tab[] = [];
	if (plugin.operations.some((operation) => !operation.ui.hidden)) tabs.push("operations");
	if (plugin.settings !== null) tabs.push("settings");
	if (plugin.accounts !== null) tabs.push("accounts");
	if (plugin.event_types.length > 0) tabs.push("events");
	return tabs;
}

/** A tab of a plugin's page. */
export const TABS = ["operations", "settings", "accounts", "events"] as const;
export type Tab = (typeof TABS)[number];
