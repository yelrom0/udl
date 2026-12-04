/**
 * ----------------
 * - AreaSection -
 * ----------------
 *
 * A placeholder page's own area (24.10): the generated operations for it, drawn in place, with
 * the line that says what the dedicated page will add and the task that builds it.
 */

import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import type { GeneratedOperation, GeneratedPlugin } from "../generated/spec";
import { setGenerated } from "../stores/generated";
import { AreaSection } from "./AreaSection";

const OP = (name: string): GeneratedOperation => ({
	name,
	title: name,
	summary: "",
	description: "",
	hints: {
		read_only: true,
		destructive: false,
		idempotent: false,
		open_world: false,
		admin: false,
		mcp: false,
	},
	ui: {
		hidden: false,
		group: null,
		order: 0,
		view: "list",
		icon: null,
		confirm_field: null,
	},
	method: null,
	path: null,
	request_schema: {},
	response_schema: {},
});
const PLUGIN: GeneratedPlugin = {
	name: "udl",
	kind: null,
	title: "udl",
	summary: "",
	has_ui_plugin: false,
	operations: [OP("list_downloads"), OP("list_schedules"), OP("download")],
	settings: null,
	accounts: null,
	event_types: [],
};

beforeEach(() => {
	setGenerated({ plugins: [PLUGIN] }, null);
});

describe("the area section", () => {
	it("says it is reading, until the generated UI is read", () => {
		setGenerated(null, "not read");

		render(
			<AreaSection note="A note." operations={["list_downloads"]} task="19.2" title="Downloads" />,
		);

		expect(screen.getByText("Reading what works here…")).toBeTruthy();
	});

	it("links to the task that replaces the page", () => {
		render(
			<AreaSection note="A note." operations={["list_downloads"]} task="19.2" title="Downloads" />,
		);

		const link = screen.getByRole("link", { name: "Task 19.2" }) as HTMLAnchorElement;
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/19.2");
		expect(screen.getByText(/A note./)).toBeTruthy();
	});

	it("shows the area's own operations, not the whole of udl's", () => {
		const { container } = render(
			<AreaSection note="A note." operations={["list_downloads"]} task="19.2" title="Downloads" />,
		);

		expect(container.textContent).toContain("list_downloads");
		expect(container.textContent).not.toContain("list_schedules");
	});

	it("says so when the area has no operations yet", () => {
		const { container } = render(
			<AreaSection note="A note." operations={[]} task="20.4" title="Schedules" />,
		);

		expect(container.textContent).toContain("Nothing here yet");
		expect(container.textContent).not.toContain("list_downloads");
	});
});
