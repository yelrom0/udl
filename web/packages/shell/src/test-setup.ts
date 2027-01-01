/**
 * What jsdom does not have: `matchMedia`, as a real (if small) implementation of the DOM's
 * interface. It keeps the listeners it is given and fires real `change` events when the
 * system's theme is said to change, so the theme store is tested against the same contract a
 * browser gives it — no casts, and no mocks.
 */

import { cleanup, configure } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { WIDE_QUERY } from "./layout";

// (A wait that gives up after one second fails on a busy machine; five lets a real fault fail.)
configure({ asyncUtilTimeout: 5000 });

// (A test's page starts empty: each test renders its own, and the one before it is taken away.)
afterEach(cleanup);

const QUERY = "(prefers-color-scheme: dark)";
const NARROW_QUERY = "(max-width: 639px)";
/** Whether a finger is the main pointer (`hasKeyboard` in @udl/ui): not, until a test says so. */
const TOUCH_QUERY = "(hover: none) and (pointer: coarse)";

export class FakeMediaQueryList extends EventTarget implements MediaQueryList {
	readonly media: string;
	#matches: boolean;

	constructor(media: string, matches: boolean) {
		super();
		this.media = media;
		this.#matches = matches;
	}

	get matches(): boolean {
		return this.#matches;
	}

	get onchange(): ((this: MediaQueryList, event: MediaQueryListEvent) => unknown) | null {
		return null;
	}

	set onchange(_handler: ((this: MediaQueryList, event: MediaQueryListEvent) => unknown) | null) {
		// (No `onchange` is set: listeners are added with addEventListener, as in a browser.)
	}

	set matchesNow(value: boolean) {
		if (this.#matches === value) {
			return;
		}
		this.#matches = value;
		this.dispatchEvent(new Event("change"));
	}

	/** The DOM's deprecated listener methods, which a browser still has. */
	addListener(_listener: (event: MediaQueryListEvent) => void): void {}
	removeListener(_listener: (event: MediaQueryListEvent) => void): void {}
}

const mediaLists = new Map<string, FakeMediaQueryList>();

/** The media query list `matchMedia` hands out for `media`, with what the system is now. */
function listFor(media: string): FakeMediaQueryList {
	let list = mediaLists.get(media);
	if (list === undefined) {
		list = new FakeMediaQueryList(media, false);
		mediaLists.set(media, list);
	}
	return list;
}

export function startFakingMatchMedia(): void {
	mediaLists.clear();
	listFor(QUERY);
	listFor(WIDE_QUERY);
	listFor(NARROW_QUERY);
	listFor(TOUCH_QUERY);
	vi.stubGlobal("matchMedia", (given: string) => {
		if (!mediaLists.has(given)) {
			throw new Error(`the test only knows ${[...mediaLists.keys()].join(", ")}, not ${given}`);
		}
		return listFor(given);
	});
}

/** Say the system changed (dark or light), as a browser does. */
export function systemIs(dark: boolean): void {
	listFor(QUERY).matchesNow = dark;
}

/** Say the viewport became wide (or narrow), as a browser does. */
export function viewportIsWide(wide: boolean): void {
	listFor(WIDE_QUERY).matchesNow = wide;
}

export function stopFakingMatchMedia(): void {
	vi.unstubAllGlobals();
	mediaLists.clear();
}

/**
 * What jsdom does not have either: `EventSource`. The page's own connection tests hand their
 * own in; a page test that does not care gets this one, which opens nothing and sends nothing.
 */
export class QuietEventSource extends EventTarget {
	static readonly CONNECTING = 0 as const;
	static readonly OPEN = 1 as const;
	static readonly CLOSED = 2 as const;

	readonly url: string;
	readonly withCredentials = false;
	readonly CONNECTING = 0 as const;
	readonly OPEN = 1 as const;
	readonly CLOSED = 2 as const;
	readyState: number = QuietEventSource.CONNECTING;
	onerror: ((this: EventSource, event: Event) => unknown) | null = null;
	onmessage: ((this: EventSource, event: MessageEvent) => unknown) | null = null;
	onopen: ((this: EventSource, event: Event) => unknown) | null = null;

	constructor(url: string | URL) {
		super();
		this.url = String(url);
	}

	close(): void {
		this.readyState = QuietEventSource.CLOSED;
	}
}

// (`defineProperty`, not `vi.stubGlobal`: a test that unsets the globals it stubbed keeps this.
// And jsdom's `EventSource` type is not one a small class can satisfy — its listeners are
// `MessageEvent` ones — so this is the page's own, given to the global the page reads.)
Object.defineProperty(globalThis, "EventSource", {
	value: globalThis.EventSource ?? QuietEventSource,
	configurable: true,
	writable: true,
});

/**
 * What jsdom has in name only: a constructed stylesheet (`new CSSStyleSheet()` is not its to
 * build) and the roots that adopt them (its `adoptedStyleSheets` takes only its own brand, which
 * a test cannot make). A browser has both; the page uses them for UI plugins' isolation, so the
 * tests get a stub of the same contract: text in, the sheets a root was given out.
 */
export class FakeStyleSheet {
	css = "";

	replaceSync(text: string): void {
		this.css = text;
	}

	static is(sheet: unknown): sheet is FakeStyleSheet {
		return sheet instanceof FakeStyleSheet;
	}
}

/** What a stylesheet says, for a test that adopted it. */
export function cssOf(sheet: CSSStyleSheet): string {
	return FakeStyleSheet.is(sheet) ? sheet.css : "";
}

Object.defineProperty(globalThis, "CSSStyleSheet", {
	value: FakeStyleSheet,
	configurable: true,
	writable: true,
});

// (One list per root, in a `WeakMap`, as a browser keeps it: assigning a root's sheets replaces
// them, and reading them back is what the page does.)
const adopted = new WeakMap<object, CSSStyleSheet[]>();

function adoptable(proto: object): void {
	Object.defineProperty(proto, "adoptedStyleSheets", {
		configurable: true,
		get(this: object): CSSStyleSheet[] {
			return adopted.get(this) ?? [];
		},
		set(this: object, sheets: CSSStyleSheet[]): void {
			adopted.set(this, sheets);
		},
	});
}

adoptable(ShadowRoot.prototype);
adoptable(Document.prototype);
