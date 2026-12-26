import { cleanup, render, screen } from "@testing-library/react";
import type { RowActionsProps } from "@udl/ui-sdk";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { MembersRowActions } from "./MembersRowActions";
import { usePeople } from "./store";

const operation = (name: string): RowActionsProps["operation"] => ({
	name,
	title: name,
	summary: "",
	view: "list",
	hints: {},
});

beforeEach(() => {
	usePeople.setState({ hubAdmin: true });
	window.history.replaceState({}, "", "/ui/people");
});

afterEach(() => {
	cleanup();
});

describe("what a hub admin may do with a person in a list", () => {
	it("sets up a security key for an active person", () => {
		render(
			<MembersRowActions
				operation={operation("list_users")}
				row={{ handle: "alice", status: "active" }}
			/>,
		);
		const link = screen.getByRole("link", { name: "Set up a security key" });
		expect(link.getAttribute("href")).toBe("/ui/security-key/alice");
	});

	it("names the person on a details view in the page's workspace", () => {
		window.history.replaceState({}, "", "/ui/w/team/people");
		render(
			<MembersRowActions
				operation={operation("get_user")}
				row={{ handle: "bob smith", status: "active" }}
			/>,
		);
		const link = screen.getByRole("link", { name: "Set up a security key for bob smith" });
		expect(link.getAttribute("href")).toBe("/ui/w/team/security-key/bob%20smith");
	});

	it("shows nothing to somebody who is not a hub admin", () => {
		usePeople.setState({ hubAdmin: false });
		const { container } = render(
			<MembersRowActions
				operation={operation("list_users")}
				row={{ handle: "alice", status: "active" }}
			/>,
		);
		expect(container.innerHTML).toBe("");
	});

	it("shows nothing for a disabled or removed person", () => {
		const { container, rerender } = render(
			<MembersRowActions
				operation={operation("list_users")}
				row={{ handle: "alice", status: "disabled" }}
			/>,
		);
		expect(container.innerHTML).toBe("");
		rerender(
			<MembersRowActions
				operation={operation("list_users")}
				row={{ handle: "alice", status: "removed" }}
			/>,
		);
		expect(container.innerHTML).toBe("");
	});

	it("shows nothing when the row has no handle, and falls back outside /ui", () => {
		window.history.replaceState({}, "", "/elsewhere/page");
		const { container, rerender } = render(
			<MembersRowActions operation={operation("list_users")} row={{ status: "active" }} />,
		);
		expect(container.innerHTML).toBe("");
		rerender(
			<MembersRowActions
				operation={operation("list_users")}
				row={{ handle: "carol", status: "active" }}
			/>,
		);
		expect(screen.getByRole("link").getAttribute("href")).toBe("/ui/security-key/carol");
	});
});
