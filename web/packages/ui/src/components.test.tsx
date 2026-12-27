import { act, fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Breadcrumbs } from "./Breadcrumbs";
import { Icon } from "./Icon";
import { Placeholder } from "./Placeholder";
import { Popout } from "./Popout";

describe("Breadcrumbs", () => {
	it("draws crumbs, links, the current page and the way back", () => {
		render(
			<Breadcrumbs
				back={{ label: "Dashboard", href: "/ui/" }}
				crumbs={[
					{ label: "Settings", href: "/ui/settings" },
					{ label: "Accounts", href: "/ui/accounts" },
					{ label: "One" },
				]}
			/>,
		);
		expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "← Dashboard" }).getAttribute("href")).toBe("/ui/");
		expect(screen.getByRole("link", { name: "Settings" }).getAttribute("href")).toBe(
			"/ui/settings",
		);
		expect(screen.getByText("One").getAttribute("aria-current")).toBe("page");
	});

	it("returns nothing when it has no crumbs and no way back", () => {
		const { container } = render(<Breadcrumbs crumbs={[]} />);
		expect(container.firstChild).toBeNull();
	});

	it("draws crumbs without a way back", () => {
		render(
			<Breadcrumbs crumbs={[{ label: "Settings", href: "/ui/settings" }, { label: "One" }]} />,
		);
		expect(screen.getByRole("navigation", { name: "Breadcrumb" })).toBeTruthy();
		expect(screen.queryByRole("link", { name: /←/ })).toBeNull();
	});

	it("shortens middle crumbs on a narrow screen and follows changes", () => {
		const listeners: (() => void)[] = [];
		const query = {
			matches: true,
			addEventListener: (_: string, listener: () => void) => listeners.push(listener),
			removeEventListener: vi.fn(),
		};
		const original = window.matchMedia;
		window.matchMedia = vi.fn(() => query as unknown as MediaQueryList);
		try {
			const { unmount } = render(
				<Breadcrumbs
					back={{ label: "Dashboard", href: "/ui/" }}
					crumbs={[
						{ label: "Settings", href: "/ui/settings" },
						{ label: "Accounts", href: "/ui/accounts" },
						{ label: "One", href: "/ui/one" },
						{ label: "Two" },
					]}
				/>,
			);
			expect(screen.getByRole("link", { name: "Accounts" }).textContent).toBe("…");
			query.matches = false;
			act(() => {
				for (const listener of listeners) listener();
			});
			expect(screen.getByRole("link", { name: "Accounts" }).textContent).toBe("Accounts");
			unmount();
		} finally {
			window.matchMedia = original;
		}
	});
});

describe("Icon", () => {
	it("draws a known icon and nothing for an unknown or missing name", () => {
		const { container } = render(<Icon name="terminal" className="h-4" />);
		expect(container.querySelector("svg")?.getAttribute("class")).toBe("h-4");
		const unknown = render(<Icon name="no-such-icon" />);
		expect(unknown.container.firstChild).toBeNull();
		const missing = render(<Icon />);
		expect(missing.container.firstChild).toBeNull();
	});
});

describe("Placeholder", () => {
	it("says what the page will be", () => {
		render(<Placeholder note="Later" title="Soon" />);
		expect(screen.getByRole("heading", { level: 1 }).textContent).toBe("Soon");
		expect(screen.getByText("Later")).toBeTruthy();
	});
});

describe("Popout", () => {
	it("calls onClick and shows its children or label", () => {
		const onClick = vi.fn();
		render(<Popout onClick={onClick} />);
		fireEvent.click(screen.getByRole("button", { name: "Pop out" }));
		expect(onClick).toHaveBeenCalledOnce();
		const custom = render(
			<Popout className="x" label="Open" onClick={onClick} title="Open window">
				<span>Go</span>
			</Popout>,
		);
		expect(screen.getByText("Go")).toBeTruthy();
		expect(custom.container.querySelector("button")?.title).toBe("Open window");
	});
});
