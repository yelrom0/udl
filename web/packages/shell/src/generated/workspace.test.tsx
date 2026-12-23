/**
 * -----------------
 * - workspace.test.tsx -
 * -----------------
 *
 * The `workspace` widget (32.10): a person chooses one of their memberships, starting at
 * their default workspace; a hub admin or the API key types one, starting at `default` and
 * may clear it for the whole hub.
 */

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import type { FieldSpec, FieldWidgetProps } from "@udl/ui-sdk";
import { useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { usePeople } from "../people/store";
import { startFakingMatchMedia, stopFakingMatchMedia } from "../test-setup";
import { WorkspaceField, WorkspacesField, workspaceStart, workspaceValues } from "./workspace";

const FIELD: FieldSpec = {
	name: "workspace",
	path: ["workspace"],
	label: "Workspace",
	widget: "text",
	asked: "workspace",
	required: false,
	advanced: false,
	order: 0,
	writeOnly: false,
};

function props(overrides: Partial<FieldWidgetProps> = {}): FieldWidgetProps {
	return {
		field: FIELD,
		value: undefined,
		onChange: vi.fn(),
		onClear: vi.fn(),
		disabled: false,
		invalid: false,
		...overrides,
	};
}

beforeEach(() => {
	startFakingMatchMedia();
	usePeople.setState({
		viewer: "person",
		hubAdmin: false,
		memberships: ["alpha"],
		defaultWorkspace: "other",
	});
});
afterEach(() => {
	stopFakingMatchMedia();
	usePeople.setState({
		viewer: "unknown",
		hubAdmin: false,
		memberships: [],
		defaultWorkspace: null,
	});
});

describe("the workspace widget", () => {
	it("starts a person at their default workspace only when they are a member of it", () => {
		expect(workspaceStart("person", false, "other", ["alpha"])).toBe("alpha");
		expect(workspaceStart("person", false, "alpha", ["alpha", "beta"])).toBe("alpha");
		expect(workspaceStart("person", false, null, ["alpha"])).toBe("alpha");
		expect(workspaceStart("person", false, null, [])).toBe("");
		expect(workspaceStart("person", true, "alpha", ["alpha"])).toBe("default");
		expect(workspaceStart("key", false, null, [])).toBe("default");
	});

	it("draws a select of only a person's memberships, starting at their first membership", () => {
		const changed = vi.fn();
		render(<WorkspaceField {...props({ value: undefined, onChange: changed, invalid: true })} />);
		const select = screen.getByLabelText("Workspace") as HTMLSelectElement;
		expect(select.tagName).toBe("SELECT");
		expect(select.value).toBe("alpha");
		expect([...select.options].map((option) => option.value)).toEqual(["alpha"]);
		expect(select.className).toContain("select-error");
		fireEvent.change(select, { target: { value: "alpha" } });
		expect(changed).toHaveBeenCalledWith("alpha");
	});

	it("draws a text field for a hub admin and clears the value when emptied", () => {
		usePeople.setState({ viewer: "person", hubAdmin: true });
		const changed = vi.fn();
		const cleared = vi.fn();
		render(
			<WorkspaceField
				{...props({ value: "default", onChange: changed, onClear: cleared, invalid: true })}
			/>,
		);
		const input = screen.getByLabelText("Workspace") as HTMLInputElement;
		expect(input.tagName).toBe("INPUT");
		expect(input.value).toBe("default");
		expect(input.className).toContain("input-error");
		fireEvent.change(input, { target: { value: "" } });
		expect(cleared).toHaveBeenCalled();
		expect(changed).not.toHaveBeenCalled();
		fireEvent.change(input, { target: { value: "beta" } });
		expect(changed).toHaveBeenCalledWith("beta");
	});

	it("fills every workspace field in a request schema at the start value", () => {
		const schema = {
			type: "object" as const,
			properties: {
				workspace: {
					anyOf: [{ type: "string" }, { type: "null" }],
					"x-udl-ui": { widget: "workspace" },
				},
				nested: {
					type: "object",
					properties: {
						workspace: { type: "string", "x-udl-ui": { widget: "workspace" } },
					},
				},
				name: { type: "string" },
			},
		};
		expect(workspaceValues(schema, "alpha")).toEqual({
			workspace: "alpha",
			nested: { workspace: "alpha" },
		});
		expect(workspaceValues(schema, "")).toEqual({});
	});
});

const WORKSPACES: FieldSpec = {
	name: "workspaces",
	path: ["workspaces"],
	label: "Workspaces",
	widget: "json",
	asked: "workspaces",
	required: false,
	advanced: false,
	order: 0,
	writeOnly: false,
};

function workspaceProps(overrides: Partial<FieldWidgetProps> = {}): FieldWidgetProps {
	return {
		field: WORKSPACES,
		value: undefined,
		onChange: vi.fn(),
		onClear: vi.fn(),
		disabled: false,
		invalid: false,
		...overrides,
	};
}

function Controlled({ initial }: { readonly initial: string[] | undefined }) {
	const [value, setValue] = useState<string[] | undefined>(initial);
	return (
		<>
			<WorkspacesField
				{...workspaceProps({
					value,
					onChange: (next) => {
						setValue(
							Array.isArray(next)
								? next.filter((one): one is string => typeof one === "string")
								: [],
						);
					},
				})}
			/>
			<button type="button" onClick={() => setValue(["delta"])}>
				load
			</button>
			<button type="button" onClick={() => setValue(undefined)}>
				reset
			</button>
		</>
	);
}

describe("the workspaces widget", () => {
	it("draws a person's memberships as boxes, ticking them into a list and clearing the last", () => {
		usePeople.setState({
			viewer: "person",
			hubAdmin: false,
			memberships: ["alpha", "beta"],
		});
		const changed = vi.fn();
		const cleared = vi.fn();
		render(
			<WorkspacesField
				{...workspaceProps({ value: ["alpha"], onChange: changed, onClear: cleared })}
			/>,
		);
		expect((screen.getByRole("checkbox", { name: "alpha" }) as HTMLInputElement).checked).toBe(
			true,
		);
		expect((screen.getByRole("checkbox", { name: "beta" }) as HTMLInputElement).checked).toBe(
			false,
		);
		fireEvent.click(screen.getByRole("checkbox", { name: "beta" }));
		expect(changed).toHaveBeenCalledWith(["alpha", "beta"]);
		cleanup();
		render(
			<WorkspacesField
				{...workspaceProps({ value: ["alpha", "beta"], onChange: changed, onClear: cleared })}
			/>,
		);
		fireEvent.click(screen.getByRole("checkbox", { name: "alpha" }));
		expect(changed).toHaveBeenCalledWith(["beta"]);
		cleanup();
		render(
			<WorkspacesField
				{...workspaceProps({ value: ["beta"], onChange: changed, onClear: cleared })}
			/>,
		);
		fireEvent.click(screen.getByRole("checkbox", { name: "beta" }));
		expect(cleared).toHaveBeenCalled();
	});

	it("draws a text field for a hub admin and the key, names comma separated, empty clearing it", () => {
		for (const state of [
			{ viewer: "person" as const, hubAdmin: true, memberships: [] },
			{ viewer: "key" as const, hubAdmin: false, memberships: [] },
		]) {
			usePeople.setState(state);
			const changed = vi.fn();
			const cleared = vi.fn();
			const view = render(
				<WorkspacesField
					{...workspaceProps({ value: ["alpha"], onChange: changed, onClear: cleared })}
				/>,
			);
			const input = screen.getByLabelText("Workspaces") as HTMLInputElement;
			expect(input.tagName).toBe("INPUT");
			expect(input.value).toBe("alpha");
			fireEvent.change(input, { target: { value: "alpha, beta" } });
			expect(changed).toHaveBeenCalledWith(["alpha", "beta"]);
			fireEvent.change(input, { target: { value: "" } });
			expect(cleared).toHaveBeenCalled();
			view.unmount();
		}
	});

	it("draws the loaded or reset value again in the text field", () => {
		usePeople.setState({ viewer: "person", hubAdmin: true, memberships: [] });
		const view = render(
			<WorkspacesField {...workspaceProps({ value: ["alpha"], onChange: vi.fn() })} />,
		);
		const input = screen.getByLabelText("Workspaces") as HTMLInputElement;
		expect(input.value).toBe("alpha");

		view.rerender(<WorkspacesField {...workspaceProps({ value: ["beta", "gamma"] })} />);
		expect(input.value).toBe("beta, gamma");

		view.rerender(<WorkspacesField {...workspaceProps({ value: undefined })} />);
		expect(input.value).toBe("");
	});

	it("draws the loaded or reset value again after the person typed in the text field", () => {
		usePeople.setState({ viewer: "person", hubAdmin: true, memberships: [] });
		render(<Controlled initial={["alpha"]} />);
		const input = screen.getByLabelText("Workspaces") as HTMLInputElement;
		expect(input.value).toBe("alpha");
		fireEvent.change(input, { target: { value: "typed" } });
		expect(input.value).toBe("typed");
		fireEvent.click(screen.getByRole("button", { name: "load" }));
		expect(input.value).toBe("delta");
		fireEvent.click(screen.getByRole("button", { name: "reset" }));
		expect(input.value).toBe("");
	});

	it("keeps what was half typed in the text field while the value it sent stays the same", () => {
		usePeople.setState({ viewer: "person", hubAdmin: true, memberships: [] });
		render(<Controlled initial={[]} />);
		const input = screen.getByLabelText("Workspaces") as HTMLInputElement;
		fireEvent.change(input, { target: { value: "alpha, " } });
		expect(input.value).toBe("alpha, ");
		fireEvent.change(input, { target: { value: "alpha, beta" } });
		expect(input.value).toBe("alpha, beta");
	});

	it("draws a loaded or reset value again in the checkboxes", () => {
		usePeople.setState({
			viewer: "person",
			hubAdmin: false,
			memberships: ["alpha", "beta", "gamma"],
		});
		const view = render(<WorkspacesField {...workspaceProps({ value: ["alpha"] })} />);
		const box = (name: string): HTMLInputElement =>
			screen.getByRole("checkbox", { name }) as HTMLInputElement;
		expect(box("alpha").checked).toBe(true);
		expect(box("beta").checked).toBe(false);

		view.rerender(<WorkspacesField {...workspaceProps({ value: ["beta"] })} />);
		expect(box("alpha").checked).toBe(false);
		expect(box("beta").checked).toBe(true);

		view.rerender(<WorkspacesField {...workspaceProps({ value: undefined })} />);
		expect(box("alpha").checked).toBe(false);
		expect(box("beta").checked).toBe(false);
	});
});
