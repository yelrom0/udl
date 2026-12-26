/**
 * The contribution registry: everything the shell draws from a contribution point, whether the
 * shell brought it or a UI plugin did. udl's own pages are registered here too, so the
 * navigation and the slots treat them like a plugin's.
 *
 * A contribution is looked up by the key its point uses: a route's path, the plugin whose
 * settings it is, the integration whose accounts it connects, an event type, or a slot.
 */

import type {
	AccountSetupProps,
	ActionEditorProps,
	AIModelProps,
	AIModelsProps,
	EventViewProps,
	FieldWidgetProps,
	FilterEditorProps,
	HeaderProps,
	Mount,
	OperationViewProps,
	PanelProps,
	PluginIdentity,
	ResultViewProps,
	RouteProps,
	RowActionsProps,
	SettingsProps,
	WidgetProps,
} from "@udl/ui-sdk";

/** The points a contribution can be drawn from, with the props its mount is given. */
export interface Points {
	routes: RouteProps;
	settings: SettingsProps;
	accountSetup: AccountSetupProps;
	eventViews: EventViewProps;
	filterEditors: FilterEditorProps;
	actionEditors: ActionEditorProps;
	widgets: WidgetProps;
	/** 29.12: what the navbar opens at the right of the page. */
	panels: PanelProps;
	/** 29.16: what the navbar draws beside the theme switch (orch's bell). */
	header: HeaderProps;
	/** 20.12: what a model has worked on, drawn on its AI page. */
	aiModel: AIModelProps;
	/** 20.12: the models in use, drawn on the AI page. */
	aiModels: AIModelsProps;
	/** 24.7: what replaces part of the page udl generates. */
	operationViews: OperationViewProps;
	resultViews: ResultViewProps;
	/** 57.9: an extra action for each row of a result table (or one object's actions). */
	rowActions: RowActionsProps;
	fieldWidgets: FieldWidgetProps;
}

/** One of them. */
export type Point = keyof Points;

/** Every point, in the order the shell reads them. */
export const POINTS: readonly Point[] = [
	"routes",
	"settings",
	"accountSetup",
	"eventViews",
	"filterEditors",
	"actionEditors",
	"widgets",
	"panels",
	"header",
	"aiModel",
	"aiModels",
	"operationViews",
	"resultViews",
	"rowActions",
	"fieldWidgets",
];

/** Something in the registry: whose it is, what it is called there, and how it mounts. */
export interface Contribution<P> {
	/** The plugin it belongs to (the shell's own pages name the shell). */
	readonly plugin: PluginIdentity;
	/** The key it is registered under. */
	readonly key: string;
	/** A widget's id within its slot (`contributes.widgets[].id`). */
	readonly id?: string;
	/** What a panel's button in the navbar says (`contributes.panels[].title`, 29.12). */
	readonly title?: string;
	/** The icon a panel's button draws, and the key that opens it (29.12). */
	readonly icon?: string;
	readonly shortcut?: string;
	/** Where a header contribution stands: beside the workspace or beside the theme switch. */
	readonly place?: "start" | "end";
	/** The key its bundle's record has it under (a widget's id; else the key). */
	readonly entry?: string;
	/** What draws it, when the shell itself does (a plugin's comes from its bundle). */
	readonly mount?: Mount<P>;
	/** Whether it draws anything for these props; a point that draws one per row hides its
	 * column when no row has one (57.9). */
	readonly visible?: (props: P) => boolean;
}

/** A page in the shell's navigation: the shell's own, or one a plugin brings. */
export interface NavEntry {
	/** Whose it is (the shell's own say `udl`). */
	readonly plugin: PluginIdentity;
	/** What it says. */
	readonly title: string;
	/** Where it goes (a plugin's is `/p/<name>/<route>`). */
	readonly to: string;
	/** The plugin's own route, as its manifest declares it (the shell's own pages have none):
	 * what a live count is matched by (29.7). */
	readonly route?: string;
	/** The live count its plugin set, if it set one (drawn as a badge). */
	readonly count?: number;
	/** The icon's name (the shell maps it to lucide's). */
	readonly icon?: string;
	/** The area whose `<area>.read` permission lets a person see this page (32.7); `null` for a
	 * page that reads nothing of its own (Account, sign-in, a UI-only plugin's pages). */
	readonly area?: string | null;
	/** Whether a person needs the area's `<area>.read` permission (the default) or its
	 * `<area>.admin` permission to see this page (32.10). */
	readonly needs?: "read" | "admin";
	/** Where the page sits: the main menu (the default) or the Settings list (45.7). */
	readonly section?: "main" | "settings";
}

/**
 * The key a point looks a contribution up by, and (for a route) the plugin whose it is. A
 * route's props carry its path, a settings panel's the plugin, and a widget's its slot; the
 * rest name their key as `lookup` (the integration, the action kind).
 */
const KEYS: { [Q in Point]: (props: Points[Q], lookup?: string) => { key: string; of?: string } } =
	{
		routes: (props, lookup) => ({
			key: props.path,
			...(lookup === undefined ? {} : { of: lookup }),
		}),
		settings: (props) => ({ key: props.plugin }),
		accountSetup: (props) => ({ key: props.integration }),
		eventViews: (props) => ({ key: eventTypeOf(props.event) }),
		filterEditors: (_props, lookup) => ({ key: lookup ?? "" }),
		actionEditors: (_props, lookup) => ({ key: lookup ?? "" }),
		widgets: (props) => ({ key: props.slot }),
		operationViews: (_props, lookup) => ({ key: lookup ?? "" }),
		resultViews: (_props, lookup) => ({ key: lookup ?? "" }),
		rowActions: (_props, lookup) => ({ key: lookup ?? "" }),
		fieldWidgets: (props) => ({ key: props.field.asked ?? props.field.widget }),
		panels: (_props, lookup) => ({ key: lookup ?? "" }),
		header: (_props, lookup) => ({ key: lookup ?? "" }),
		aiModel: (_props, lookup) => ({ key: lookup ?? "" }),
		aiModels: (_props, lookup) => ({ key: lookup ?? "" }),
	};

/** The type of the event an event view is drawn for (its `type`). */
export function eventTypeOf(event: { readonly [key: string]: unknown }): string {
	const type = event.type;
	return typeof type === "string" ? type : "";
}

/** What a point looks a contribution up by, from the props it is given. */
export function keyOf<P extends Point>(
	point: P,
	props: Points[P],
	lookup?: string,
): { key: string; of?: string } {
	return KEYS[point](props, lookup);
}

/** The contributions of one point, by key. */
export class Contributions<P> {
	readonly #byKey = new Map<string, Contribution<P>[]>();

	/** Add one, after the ones already under its key. */
	add(key: string, contribution: Contribution<P>): void {
		const found = this.#byKey.get(key);
		if (found === undefined) {
			this.#byKey.set(key, [contribution]);
			return;
		}
		found.push(contribution);
	}

	/** The ones under `key`. */
	at(key: string): readonly Contribution<P>[] {
		return this.#byKey.get(key) ?? [];
	}

	/** Every one, whatever its key, in the order they were added. */
	every(): readonly Contribution<P>[] {
		return [...this.#byKey.values()].flat();
	}

	/**
	 * The ones an event type is drawn with: those registered for it, and those whose key ends
	 * with `.*` and is a prefix of it (a manifest's `"gmail.*"`).
	 */
	matching(eventType: string): readonly Contribution<P>[] {
		const found = [...this.at(eventType)];
		for (const [key, contributions] of this.#byKey) {
			if (!key.endsWith(".*")) {
				continue;
			}
			const prefix = key.slice(0, -1);
			if (eventType.startsWith(prefix)) {
				found.push(...contributions);
			}
		}
		return found;
	}

	/**
	 * The ones a name is drawn with: those registered for it, then those whose key ends with
	 * `*` and is a prefix of it (a manifest's `"gmail_*"`, 24.7).
	 */
	prefixed(name: string): readonly Contribution<P>[] {
		const found = [...this.at(name)];
		for (const [key, contributions] of this.#byKey) {
			if (key.endsWith("*") && name.startsWith(key.slice(0, -1))) {
				found.push(...contributions);
			}
		}
		return found;
	}

	/** Forget everything (a test's own registry, and a page that signs out). */
	clear(): void {
		this.#byKey.clear();
	}
}

/** The shell's registry: one list per point, and the navigation's pages. */
export class Registry {
	readonly nav: NavEntry[] = [];

	readonly #points: { [P in Point]: Contributions<Points[P]> } = {
		routes: new Contributions<RouteProps>(),
		settings: new Contributions<SettingsProps>(),
		accountSetup: new Contributions<AccountSetupProps>(),
		eventViews: new Contributions<EventViewProps>(),
		filterEditors: new Contributions<FilterEditorProps>(),
		actionEditors: new Contributions<ActionEditorProps>(),
		widgets: new Contributions<WidgetProps>(),
		panels: new Contributions<PanelProps>(),
		header: new Contributions<HeaderProps>(),
		aiModel: new Contributions<AIModelProps>(),
		aiModels: new Contributions<AIModelsProps>(),
		operationViews: new Contributions<OperationViewProps>(),
		resultViews: new Contributions<ResultViewProps>(),
		rowActions: new Contributions<RowActionsProps>(),
		fieldWidgets: new Contributions<FieldWidgetProps>(),
	};

	/** One point's contributions. */
	point<P extends Point>(point: P): Contributions<Points[P]> {
		return this.#points[point];
	}

	/** Forget every point's, and the navigation's (a page that signs out). */
	clear(): void {
		for (const point of POINTS) {
			this.#points[point].clear();
		}
		this.nav.length = 0;
	}
}
