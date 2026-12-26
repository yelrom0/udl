/**
 * Where a contribution is drawn: its own shadow root (or the shell's DOM), the plugin's
 * stylesheets adopted there, its `@property` rules hoisted to the document (a shadow root
 * ignores them), and a wrapper carrying the theme.
 */

import { beforeEach, describe, expect, it, vi } from "vitest";
import type { UIPluginInfo } from "../stores/plugins";
import { cssOf } from "../test-setup";
import { clearHoisted, prepare } from "./dom";

const GMAIL: UIPluginInfo = {
	name: "gmail",
	version: "0.1.0",
	base_url: "/ui/plugins/gmail/",
	entry_url: "/ui/plugins/gmail/index.js",
	styles: ["/ui/plugins/gmail/index.css"],
	isolation: "shadow",
	contributes: {},
	plugin: "gmail",
};

const TAILWIND = `.card { color: rgb(1, 2, 3); }
@property --angle { syntax: "<angle>"; inherits: false; initial-value: 0deg; }`;

/** A `fetch` that answers each stylesheet's text. */
const serving = (text = TAILWIND): typeof globalThis.fetch =>
	vi.fn(async () => new Response(text, { status: 200 }));

beforeEach(clearHoisted);

describe("preparing where a plugin draws", () => {
	it("gives a shadow plugin an open shadow root, with its stylesheet adopted", async () => {
		const host = document.createElement("div");

		const point = await prepare(host, GMAIL, { theme: "dark", fetch: serving() });

		expect(host.shadowRoot?.mode).toBe("open");
		const sheets = host.shadowRoot?.adoptedStyleSheets ?? [];
		expect(sheets.map(cssOf)).toHaveLength(1);
		expect(sheets.map(cssOf)[0]).toContain("rgb(1, 2, 3)");
		expect(host.shadowRoot?.contains(point.target)).toBe(true);
	});

	it("gives the wrapper the theme, and draws the plugin inside it", async () => {
		const host = document.createElement("div");

		const point = await prepare(host, GMAIL, { theme: "dark", fetch: serving() });

		expect(point.wrapper.dataset.theme).toBe("dark");
		expect(point.wrapper.contains(point.target)).toBe(true);
		expect(point.target).not.toBe(host);
	});

	it("takes the page's font stack from --font-sans instead of repeating it", async () => {
		document.documentElement.style.setProperty("--font-sans", '"Test Sans", sans-serif');
		const host = document.createElement("div");
		try {
			const point = await prepare(host, GMAIL, { theme: "dark", fetch: serving() });
			expect(point.wrapper.style.getPropertyValue("--font-sans")).toBe('"Test Sans", sans-serif');
			expect(point.wrapper.style.fontFamily).toBe("var(--font-sans)");
		} finally {
			document.documentElement.style.removeProperty("--font-sans");
		}
	});

	it("gives the wrapper the theme's tokens, so a shadow root has daisyUI's palette", async () => {
		// (daisyUI registers its colours with `@property ... inherits: false`, so they do not
		// reach a plugin's shadow root on their own; the wrapper carries them instead.)
		const host = document.createElement("div");

		const point = await prepare(host, GMAIL, {
			theme: "dark",
			tokens: { "--color-primary": "oklch(45% .24 277.023)" },
			fetch: serving(),
		});

		expect(point.wrapper.style.getPropertyValue("--color-primary")).toBe("oklch(45% .24 277.023)");
		expect(point.target.style.getPropertyValue("--color-primary")).toBe("");
	});

	it("leaves a plugin that asks for no isolation in the shell's own DOM", async () => {
		const host = document.createElement("div");

		const point = await prepare(
			host,
			{ ...GMAIL, isolation: "none" },
			{ theme: "light", fetch: serving() },
		);

		expect(host.shadowRoot).toBeNull();
		expect(point.wrapper.parentElement).toBe(host);
		expect(point.target.parentElement).toBe(point.wrapper);
		expect(point.wrapper.dataset.theme).toBe("light");
	});

	it("hoists a plugin's @property rules to one document-level sheet, once", async () => {
		await prepare(document.createElement("div"), GMAIL, { theme: "dark", fetch: serving() });
		await prepare(document.createElement("div"), GMAIL, { theme: "dark", fetch: serving() });

		const hoisted = document.adoptedStyleSheets
			.map(cssOf)
			.filter((css) => css.includes("@property"));
		expect(hoisted).toEqual([
			'@property --angle { syntax: "<angle>"; inherits: false; initial-value: 0deg; }',
		]);
	});

	it("hoists a second stylesheet's @property rules to the same plugin's sheet", async () => {
		const two = [
			'@property --angle { syntax: "<angle>"; inherits: false; initial-value: 0deg; }',
			'@property --tint { syntax: "<color>"; inherits: false; initial-value: red; }',
		];
		const fetch = vi.fn(
			async (input: RequestInfo | URL) =>
				new Response(String(input).endsWith("two.css") ? two[1] : two[0], { status: 200 }),
		);

		await prepare(
			document.createElement("div"),
			{ ...GMAIL, styles: ["/ui/plugins/gmail/one.css"] },
			{ theme: "dark", fetch },
		);
		await prepare(
			document.createElement("div"),
			{ ...GMAIL, styles: ["/ui/plugins/gmail/two.css"] },
			{ theme: "dark", fetch },
		);

		const sheets = document.adoptedStyleSheets
			.map(cssOf)
			.filter((css) => css.includes("@property"));
		expect(sheets).toHaveLength(1);
		expect(sheets[0]).toContain("--angle");
		expect(sheets[0]).toContain("--tint");
	});

	it("hoists nothing when a plugin has no @property rules", async () => {
		await prepare(document.createElement("div"), GMAIL, {
			theme: "dark",
			fetch: serving(".card { color: red; }"),
		});

		expect(document.adoptedStyleSheets).toHaveLength(0);
	});

	it("says which stylesheet could not be read", async () => {
		const fetch = vi.fn(async () => new Response("", { status: 404 }));

		await expect(
			prepare(document.createElement("div"), GMAIL, { theme: "dark", fetch }),
		).rejects.toThrow("udl could not read /ui/plugins/gmail/index.css: it answered 404");
	});

	it("does not let a prepare that arrives late empty the root a later one drew into", async () => {
		// (A remount while the first's stylesheets are still on their way: the first answers
		// last, and must not wipe what the page is showing.)
		const host = document.createElement("div");
		let answerFirst: () => void = () => {};
		const firstText = new Promise<string>((resolve) => {
			answerFirst = () => resolve(".first { color: red; }");
		});
		const first = prepare(host, GMAIL, {
			theme: "light",
			fetch: async () => new Response(await firstText, { status: 200 }),
		});
		const second = prepare(host, GMAIL, {
			theme: "light",
			fetch: async () => new Response(".second { color: blue; }", { status: 200 }),
		});

		answerFirst();
		const [stale, live] = await Promise.all([first, second]);

		expect(host.shadowRoot?.contains(live.wrapper)).toBe(true);
		expect(host.shadowRoot?.contains(stale.wrapper)).toBe(false);
		expect(host.shadowRoot?.children).toHaveLength(1);
	});

	it("makes the wrapper transparent for the header point, whatever its parent's class", async () => {
		const host = document.createElement("div");
		const slot = document.createElement("div");
		slot.className = "udl-header-slot";
		slot.append(host);

		const header = await prepare(host, GMAIL, {
			theme: "light",
			fetch: serving(),
			point: "header",
		});
		expect(header.wrapper.style.backgroundColor).toBe("transparent");
		expect(header.wrapper.style.getPropertyValue("--root-bg")).toBe("transparent");

		const insideSlot = document.createElement("div");
		slot.append(insideSlot);
		const dashboard = await prepare(insideSlot, GMAIL, {
			theme: "light",
			fetch: serving(),
			point: "dashboard",
		});
		expect(dashboard.wrapper.style.backgroundColor).toBe("");
		expect(dashboard.wrapper.style.getPropertyValue("--root-bg")).toBe("");
	});
});
