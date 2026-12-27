import type { ReactNode } from "react";
import { afterEach, describe, expect, it } from "vitest";
import type { UIContext } from "./index";
import { Breadcrumbs, react } from "./react";

const context = {
	api: {},
	plugin: { name: "gmail", version: "0.1.0", baseUrl: "/ui/plugins/gmail/" },
	navigate: () => {},
	lastAddress: () => null,
	cameFrom: () => null,
	remember: () => {},
	setNavCount: () => {},
	toast: () => {},
	confirm: async () => true,
	call: async () => null,
	callIn: async () => null,
	events: { subscribe: () => () => {} },
	changes: () => () => {},
	theme: { mode: "light", name: "udl", tokens: {}, onChange: () => () => {} },
	stores: {},
} as unknown as UIContext;

type Props = {
	readonly crumbs: readonly { readonly label: string; readonly href?: string | undefined }[];
	readonly back?: { readonly label: string; readonly href: string } | undefined;
};

const Draw = (props: Props): ReactNode => Breadcrumbs(props);

function draw(props: Props): HTMLElement {
	const target = document.createElement("div");
	react(Draw)(target, props, context);
	return target;
}

afterEach(() => {
	document.body.innerHTML = "";
});

describe("Breadcrumbs", () => {
	it("draws nothing when there is no crumb and no way back", () => {
		const target = draw({ crumbs: [] });
		expect(target.innerHTML).toBe("");
	});

	it("draws the way back, links before the last, the middle shortened and titles", () => {
		const target = draw({
			back: { label: "Ready to merge", href: "/ui/p/orch/merge?project=udl" },
			crumbs: [
				{ label: "Inbox", href: "/ui/p/orch/inbox" },
				{ label: "udl", href: "/ui/p/orch/board?project=udl" },
				{ label: "Task 1.1 A long title" },
			],
		});
		const nav = target.querySelector('nav[aria-label="Breadcrumb"]');
		expect(nav).not.toBeNull();
		const links = [...target.querySelectorAll("a")];
		expect(links.map((one) => one.textContent)).toEqual(["← Ready to merge", "Inbox", "udl"]);
		expect(links[0]?.getAttribute("href")).toBe("/ui/p/orch/merge?project=udl");
		expect(links[2]?.textContent).toBe("udl");
		expect(links[2]?.getAttribute("title")).toBe("udl");
		const last = target.querySelector('[aria-current="page"]');
		expect(last?.textContent).toBe("Task 1.1 A long title");
		expect(last?.getAttribute("title")).toBe("Task 1.1 A long title");
	});

	it("draws a single crumb that is the page itself", () => {
		const target = draw({ crumbs: [{ label: "Inbox" }] });
		expect(target.querySelectorAll("a")).toHaveLength(0);
		expect(target.querySelector('[aria-current="page"]')?.textContent).toBe("Inbox");
	});

	it("draws its own separators and styles without classes a plugin's bundle may not hold", () => {
		const target = draw({
			back: { label: "Dashboard", href: "/ui/" },
			crumbs: [{ label: "Inbox", href: "/ui/p/orch/inbox" }, { label: "Q&A" }],
		});
		expect(target.querySelectorAll("[class]")).toHaveLength(0);
		const list = target.querySelector("ul");
		expect(list).not.toBeNull();
		expect([...(list?.children ?? [])].every((child) => child.tagName === "LI")).toBe(true);
		const separators = [...target.querySelectorAll('[aria-hidden="true"]')];
		expect(separators.map((one) => one.textContent)).toEqual(["›", "›"]);
		for (const separator of separators) {
			expect(separator.parentElement?.tagName).toBe("LI");
		}
		for (const separator of separators) {
			const style = (separator as HTMLElement).style;
			expect(style.marginLeft).not.toBe("");
			expect(style.marginRight).not.toBe("");
		}
		const links = [...target.querySelectorAll("a")];
		expect(links).toHaveLength(2);
		for (const link of links) {
			expect((link as HTMLElement).style.textDecorationLine).toBe("underline");
		}
	});

	it("shortens the middle crumbs to … on a phone width", () => {
		const original = window.matchMedia;
		window.matchMedia = (() =>
			({
				matches: true,
				addEventListener: () => {},
				removeEventListener: () => {},
			}) as unknown as MediaQueryList) as typeof window.matchMedia;
		try {
			const target = draw({
				crumbs: [
					{ label: "Inbox", href: "/ui/p/orch/inbox" },
					{ label: "udl", href: "/ui/p/orch/board" },
					{ label: "Task 1.1" },
				],
			});
			const links = [...target.querySelectorAll("a")];
			expect(links.map((one) => one.textContent)).toEqual(["Inbox", "…"]);
			expect(links[1]?.getAttribute("aria-label")).toBe("udl");
		} finally {
			window.matchMedia = original;
		}
	});
});
