/**
 * --------
 * - index -
 * --------
 *
 * What a udl UI plugin is written against: `defineUIPlugin(spec)`, the `Mount` contract every
 * contribution follows, and the `UIContext` the shell gives it. The manifest's types (what a
 * bundle's `manifest.json` says) are `./manifest`'s, generated from udl's own model.
 *
 * Nothing here imports React: a plugin built with React takes `./react`'s `react(Component)`,
 * and a plugin built with anything else (or plain DOM) writes a `Mount` itself.
 */

import type { FieldWidgetProps } from "./schema";

export type {
	Contributions,
	Generated,
	GeneratedNav,
	NavItem,
	Panel,
	UIManifest,
	Widget,
} from "./manifest";
export type { FieldOption, FieldSpec, FieldWidget, FieldWidgetProps } from "./schema";
export {
	fieldsOf,
	fieldWidgets,
	isJsonObject,
	resolveRefs,
	valueAt,
	withoutValue,
	withValue,
} from "./schema";

/** The SDK's version: what a manifest's `sdk` range (`^MAJOR.MINOR`) is checked against. */
export const version = "1.2.0";

/** A crumb: a page on the way here, or (the last) the page itself, which is never a link. */
export type Crumb = {
	readonly label: string;
	/** Where the crumb goes; the page itself has none. */
	readonly href?: string | undefined;
};

/** A page visited in this tab, as the shell remembers it for the way back (45.14). */
export type VisitedPage = {
	readonly path: string;
	readonly address: string;
	readonly title: string;
	/** The workspace the page belongs to (`default` when its address names none). */
	readonly workspace: string;
};

/** JSON, as the API sends it. */
export type JsonValue =
	| string
	| number
	| boolean
	| null
	| JsonValue[]
	| { [key: string]: JsonValue };

/** A JSON object (a request's body, an event's data). */
export type JsonObject = { [key: string]: JsonValue };

/** The plugin the contribution belongs to: its name, its version, and where its files are. */
export type PluginIdentity = {
	name: string;
	version: string;
	baseUrl: string;
};

/** The shell's theme: the mode, the daisyUI theme's name, and its tokens (CSS custom properties). */
export type Theme = {
	mode: "light" | "dark";
	name: string;
	tokens: Readonly<Record<string, string>>;
	/** Called on every change; returns what stops the listening. */
	onChange(listener: (theme: Theme) => void): () => void;
};

/** One of the shell's stores (read-only: its data is the shell's to change). */
export type Store<T = unknown> = {
	getState(): T;
	subscribe(listener: (state: T) => void): () => void;
};

/** The live connection: `subscribe` to the events a filter matches. */
export type EventSource = {
	subscribe(filter: string | JsonObject, callback: (event: JsonObject) => void): () => void;
};

/** One record change a live page may follow (no content: just what to read again). */
export type ChangeNotice = {
	readonly workspace: string;
	readonly kind: string;
	readonly resource: string;
};

/** The live record changes: call with the kinds a page draws and a callback, and get back the
 * unsubscribe. A notice's kind `*` asks for a full read again (the connection came back or
 * lagged). */
export type ChangesSource = (
	kinds: readonly string[],
	callback: (change: ChangeNotice) => void,
) => () => void;

/**
 * All a plugin gets from the shell. It holds no state of its own: the shell's stores, its
 * session, its theme and its router are what a plugin draws from and asks.
 */
export type UIContext = {
	/** The shell's typed API client (18.2), on the shell's own session. */
	api: unknown;
	/** Calls any operation by name: what an operation a plugin's plugin adds is reached by.
	 * A failed call throws an error carrying udl's `status` and `info` (`code`, `message`, `hint`). */
	call(name: string, request?: JsonObject): Promise<JsonValue>;
	/** Calls any operation in another workspace the person may open: the request carries that
	 * workspace's `X-UDL-Workspace`, never the one the page is showing. Only for a workspace
	 * `/session/workspaces` names. The server decides whether the person may open it; the shell
	 * does not check it. */
	callIn(workspace: string, name: string, request?: JsonObject): Promise<JsonValue>;
	/** The shared live connection. */
	events: EventSource;
	/** The shared live record changes. */
	changes: ChangesSource;
	theme: Theme;
	/** The shell's stores, by name (`runs`, `downloads`, `plugins`, `toasts`, `person`).
	 * `person` is `{ id: string | null }`: the signed-in person's id (or `"key"`), null signed out. */
	stores: Readonly<Record<string, Store>>;
	navigate(to: string): void;
	/** The last address this tab had for `path` (like `/p/orch/board`), as it was left. */
	lastAddress(path: string): string | null;
	/** The page this tab came from, when there is one before this one. */
	cameFrom(): VisitedPage | null;
	/** Remember the title of the page being drawn, for the way back to it. */
	remember(title: string): void;
	/** Put a live count on one of this plugin's own nav entries, or take it off with `null`
	 * (29.7's question count). `route` is the route as its manifest declares it. */
	setNavCount(route: string, count: number | null): void;
	toast(message: string, kind?: "info" | "success" | "warning" | "error"): void;
	confirm(question: string, options?: { ok?: string; cancel?: string }): Promise<boolean>;
	/** Open one of the shell's side panels by its key (66.4: a chat moved from a comment box). */
	openPanel?(key: string): void;
	/** Close one of the shell's side panels by its key. */
	closePanel?(key: string): void;
	/** The plugin this contribution belongs to. */
	plugin: PluginIdentity;
};

/** What a mount hands back: the shell calls these as the props change and on navigation. */
export type Mounted<P> = {
	update(props: P): void;
	unmount(): void;
};

/**
 * What every contribution is, whatever it is built with: a function of the target, the props
 * and the context, which returns `update` and `unmount`.
 */
export type Mount<P> = (target: HTMLElement, props: P, ctx: UIContext) => Mounted<P>;

/** A page of the plugin's own (its manifest's `routes`). */
export type RouteProps = {
	/** The route (`inbox`, `message/$id`), as the shell has it. */
	path: string;
	/** What the route's `$name`s were. */
	params: Readonly<Record<string, string>>;
	/** The query's parameters. */
	search: Readonly<Record<string, string>>;
};

/** A settings panel for a plugin (its manifest's `settings`). */
export type SettingsProps = {
	/** The plugin whose settings these are. */
	plugin: string;
	/** What `get_plugin_settings` answers: the values, where each comes from, and their schema. */
	info: JsonObject;
	/** Saves these values (a secret's goes to the secret store, never to a database). The shell
	 * leaves out what must not be sent, as its own form does: a field `info.file_only` names
	 * (udl refuses it, and it is the config file's), and a value it did not change (a secret it
	 * gave as a mask). */
	save(values: JsonObject): Promise<void>;
};

/** How an integration's accounts are connected (its manifest's `accountSetup`). */
export type AccountSetupProps = {
	/** The integration. */
	integration: string;
	/** The account being set up, when one is being changed; a new one has none. */
	account?: string;
	/** Says it is done, and the shell reloads the accounts. */
	done(): void;
};

/** How one of the plugin's events looks, in the timeline and in detail (`eventViews`). */
export type EventViewProps = {
	/** The event: its type, its data, and when it happened. */
	event: JsonObject;
};

/** An editor for an integration's source filter (`filterEditors`). */
export type FilterEditorProps = {
	/** The filter, in its tree form (`null` for none). */
	value: JsonObject | null;
	onChange(value: JsonObject | null): void;
	/** The event types it may match (their names and their fields' schemas). */
	eventTypes: readonly JsonObject[];
};

/** An editor for an action kind's options (`actionEditors`). */
export type ActionEditorProps = {
	/** The options, as the action has them (they may hold templates). */
	options: JsonObject;
	onChange(options: JsonObject): void;
	/** The action kind's options model, as a JSON Schema. */
	schema: JsonObject;
};

/** Something in one of the shell's slots (`widgets`). */
export type WidgetProps = {
	/** The slot it is drawn in (`dashboard`...). */
	slot: string;
	/** The shell's plugin: the one whose widget this is. */
	plugin: PluginIdentity;
};

/**
 * A panel of the plugin's, drawn at the right of the page (29.12): the navbar's button opens
 * it, and it is drawn only while it is open.
 */
export type PanelProps = {
	/** Whether it is open (a panel in its own window is always open). */
	open: boolean;
	/** Close it: its navbar button, Ctrl+J again, or its own Close. */
	close(): void;
	/** Open it in a window of its own (`/ui/panel/<plugin>/<id>`), and close this one. */
	popOut(): void;
};

/** An operation, as a UI plugin that replaces part of its page is shown it (24.7). */
export type GuidedOperation = {
	/** Its name (the API's operationId). */
	name: string;
	title: string;
	summary: string;
	/** Where it opens: a list runs itself, a form waits for Run. */
	view: "list" | "detail" | "form" | "action";
	/** What it does to the world (udl's hints: read-only, destructive, admin...). */
	hints: Readonly<Record<string, boolean>>;
};

/** An operation's panel, replaced by a plugin's own (`operationViews`, 24.7). */
export type OperationViewProps = {
	/** The operation it stands for. */
	operation: GuidedOperation;
	/** Its request's JSON Schema (what a form would be drawn from). */
	schema: JsonValue;
	/** Runs it with these values, and answers what udl answered. */
	run(values: JsonObject): Promise<JsonValue>;
};

/** An operation's result, drawn by a plugin of its own (`resultViews`, 24.7). */
export type ResultViewProps = {
	/** The operation whose result this is. */
	operation: GuidedOperation;
	/** What it answered. */
	value: JsonValue;
};

/** One row's actions, added beside the generated columns of an operation's result (57.9). */
export type RowActionsProps = {
	/** The operation whose result this row belongs to. */
	operation: GuidedOperation;
	/** The row as udl answered it (or the single object of a details view). */
	row: JsonObject;
};

/** What a plugin draws in the navbar, beside the theme switch (29.16): `Component` gives it the
 * page's own context, so it asks for nothing of its own — and it is drawn on every page. */
export type HeaderProps = Record<never, never>;

/** What a plugin draws on a model's page (20.12): what the model has worked on. The shell
 * gives it the model, the filters in the address, and a way to change them. */
export type AIModelProps = {
	/** The model's provider (empty when the model has no prefix). */
	provider: string;
	/** The model's name within its provider. */
	name: string;
	/** Only rows of this kind (empty: every kind). */
	kind: string;
	/** Only rows of this project (empty: every project the person may read). */
	project: string;
	/** Put new filters in the address (kind and project). */
	onFilter(filters: { kind: string; project: string }): void;
};

/** What a plugin draws in the "In use" part of the AI page (20.12): the models in use, with
 * the address of each model's page given by the shell. */
export type AIModelsProps = {
	/** The address of a model's page (provider and name). */
	modelHref(provider: string, name: string): string;
};

/** What a UI plugin's entry exports: its contributions, by point. */
export type UIPluginSpec = {
	routes?: Record<string, Mount<RouteProps>>;
	settings?: Record<string, Mount<SettingsProps>>;
	accountSetup?: Record<string, Mount<AccountSetupProps>>;
	eventViews?: Record<string, Mount<EventViewProps>>;
	filterEditors?: Record<string, Mount<FilterEditorProps>>;
	actionEditors?: Record<string, Mount<ActionEditorProps>>;
	widgets?: Record<string, Mount<WidgetProps>>;
	/** What it opens at the right of the page (29.12), by its panel's id. */
	panels?: Record<string, Mount<PanelProps>>;
	/** What it draws in the navbar (29.16), by its key: orch's bell is the first. */
	header?: Record<string, Mount<HeaderProps>>;
	/** What it draws on a model's page (20.12), by its key: what the model worked on. */
	aiModel?: Record<string, Mount<AIModelProps>>;
	/** What it draws in the "In use" part of the AI page (20.12), by its key. */
	aiModels?: Record<string, Mount<AIModelsProps>>;
	/** The operations whose panel it replaces (its manifest's `operationViews`, 24.7). */
	operationViews?: Record<string, Mount<OperationViewProps>>;
	/** The operations whose result it draws (its manifest's `resultViews`, a `*` prefix too). */
	resultViews?: Record<string, Mount<ResultViewProps>>;
	/** The operations whose result rows get an extra action column (57.9). */
	rowActions?: Record<string, Mount<RowActionsProps>>;
	/** Its field widgets, by the name a field's `x-udl-ui.widget` asks for (24.7). */
	fieldWidgets?: Record<string, Mount<FieldWidgetProps>>;
};

/**
 * A UI plugin's entry: `export default defineUIPlugin({ routes: { inbox: react(Inbox) } })`.
 * It is the spec itself (there is nothing to add), so a bundle built by hand is one too.
 */
export function defineUIPlugin<const S extends UIPluginSpec>(spec: S): S {
	return spec;
}
