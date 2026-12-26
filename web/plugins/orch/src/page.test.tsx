import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Page } from "./page";
import { fakeCtx } from "./testing/fake";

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

	it("gives the way back to the page before when it is not on the trail", () => {
		window.history.replaceState(null, "", "/ui/p/orch/tasks/1.1");
		const fake = fakeCtx(async () => ({}));
		const remember = vi.fn();
		fake.ctx.cameFrom = () => ({
			path: "/p/orch/merge",
			address: "/ui/p/orch/merge?project=udl",
			title: "Ready to merge",
			workspace: "default",
		});
		fake.ctx.lastAddress = (path) =>
			path === "/p/orch/merge" ? "/ui/p/orch/merge?project=udl&from=task" : null;
		fake.ctx.remember = remember;
		render(
			<Page
				ctx={fake.ctx}
				crumbs={[
					{ label: "Inbox", href: "/ui/p/orch/inbox" },
					{ label: "udl", href: "/ui/p/orch/board" },
					{ label: "Task 1.1" },
				]}
				title="Task 1.1"
			>
				<p>its spec</p>
			</Page>,
		);
		expect(screen.getByRole("link", { name: "← Ready to merge" }).getAttribute("href")).toBe(
			"/ui/p/orch/merge?project=udl&from=task",
		);
		expect(remember).toHaveBeenCalledWith("Task 1.1");
	});

	it("says Back when the page before had no title, and keeps its address when no kept address is there", () => {
		window.history.replaceState(null, "", "/ui/p/orch/tasks/1.1");
		const fake = fakeCtx(async () => ({}));
		fake.ctx.cameFrom = () => ({
			path: "/p/orch/merge",
			address: "/ui/p/orch/merge?project=udl",
			title: "",
			workspace: "default",
		});
		fake.ctx.lastAddress = () => null;
		render(
			<Page ctx={fake.ctx} crumbs={[{ label: "Task 1.1" }]} title="Task 1.1">
				<p>its spec</p>
			</Page>,
		);
		expect(screen.getByRole("link", { name: "← Back" }).getAttribute("href")).toBe(
			"/ui/p/orch/merge?project=udl",
		);
	});

	it("draws no arrow when the page before is on the trail", () => {
		window.history.replaceState(null, "", "/ui/p/orch/tasks/1.1");
		const fake = fakeCtx(async () => ({}));
		fake.ctx.cameFrom = () => ({
			path: "/p/orch/board",
			address: "/ui/p/orch/board?project=udl",
			title: "Board",
			workspace: "default",
		});
		render(
			<Page
				ctx={fake.ctx}
				crumbs={[
					{ label: "Inbox", href: "/ui/p/orch/inbox" },
					{ label: "udl", href: "/ui/p/orch/board" },
					{ label: "Task 1.1" },
				]}
				title="Task 1.1"
			>
				<p>its spec</p>
			</Page>,
		);
		expect(screen.queryByRole("link", { name: /←/ })).toBeNull();
	});
});
