import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Page } from "./page";

describe("<Page>", () => {
	it("says where the reader is, every crumb but the last a link", () => {
		render(
			<Page
				crumbs={[
					{ label: "Inbox", href: "/ui/p/orch/inbox" },
					{ label: "udl", href: "/ui/p/orch/board" },
					{ label: "Task 29.13 Titles as links" },
				]}
				title="Task 29.13"
			>
				<p>its spec</p>
			</Page>,
		);

		const nav = screen.getByRole("navigation", { name: "Breadcrumb" });
		const links = screen.getAllByRole("link");
		expect(links.map((one) => one.textContent)).toEqual(["Inbox", "udl"]);
		expect(nav.textContent).toContain("Task 29.13 Titles as links");
		expect(screen.getByText("Task 29.13 Titles as links").tagName).toBe("SPAN");
	});

	it("draws no breadcrumb when it was given none", () => {
		render(
			<Page title="Board">
				<p>its panes</p>
			</Page>,
		);

		expect(screen.queryByRole("navigation", { name: "Breadcrumb" })).toBeNull();
	});
});
