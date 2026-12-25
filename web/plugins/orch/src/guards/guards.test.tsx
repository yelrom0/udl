import { fireEvent, render, screen, within } from "@testing-library/react";
import type { JsonObject, JsonValue, RouteProps } from "@udl/ui-sdk";
import { describe, expect, it } from "vitest";
import { fakeCtx, settle } from "../testing/fake";
import { GuardsPage } from "./guards";

/** A guard as udl answers it. */
function guard(extra: Record<string, unknown> = {}) {
	return {
		command: ["make", "check"],
		title: "Make check",
		on: "push",
		required: true,
		enabled: true,
		paths: [],
		step: 1,
		within: null,
		memory: null,
		env: {},
		run_in: "host",
		...extra,
	};
}

function guardsAnswer(extra: Record<string, unknown> = {}) {
	return {
		project: "udl",
		guards: {},
		defaults: {},
		defaults_problem: null,
		last: {},
		may_change: true,
		...extra,
	};
}

function answerFor(overrides: Record<string, unknown> = {}) {
	const repoAnswer = guardsAnswer({
		repo: "udl",
		guards: {
			gate: guard(),
			lint: guard({
				command: ["make", "lint"],
				title: "Lint",
				on: "request",
				required: false,
				within: 15,
			}),
		},
		last: {
			gate: { state: "passed", when: "2026-12-26T00:00:00Z", seconds: 12.5, task: "F-1.1" },
		},
	});
	const answer = (name: string, request: JsonObject): JsonValue => {
		if (name in overrides) {
			const value = overrides[name];
			return typeof value === "function"
				? (value as (r: JsonObject) => JsonValue)(request)
				: (value as JsonValue);
		}
		if (name === "orch_list_projects") {
			return { projects: [{ name: "udl", title: "udl" }] };
		}
		if (name === "orch_get_project") {
			return { project: { name: "udl", title: "udl" }, repos: [{ name: "udl", title: "udl" }] };
		}
		if (name === "orch_list_guards") {
			if (request.repo === "udl") {
				return repoAnswer as unknown as JsonValue;
			}
			return guardsAnswer({ guards: { gate: guard() } }) as unknown as JsonValue;
		}
		return {};
	};
	return answer;
}

function props(search: Record<string, string> = {}): RouteProps {
	return { path: "guards", params: {}, search };
}

async function drawn(overrides: Record<string, unknown> = {}, search: Record<string, string> = {}) {
	const fake = fakeCtx(answerFor(overrides));
	render(<GuardsPage ctx={fake.ctx} {...props(search)} />);
	for (let i = 0; i < 8; i++) {
		await settle();
	}
	await screen.findByRole("heading", { level: 1, name: "Guards" });
	return fake;
}

describe("the guards page", () => {
	it("shows the project's guards and each repo's, with the last result and where a repo guard comes from", async () => {
		await drawn({
			orch_list_guards: (request: JsonObject) => {
				if (request.repo === "udl") {
					return guardsAnswer({
						repo: "udl",
						guards: { gate: guard(), lint: guard({ command: ["make", "lint"], title: "Lint" }) },
						last: {
							gate: { state: "passed", when: "2026-12-26T00:00:00Z", seconds: 12.5, task: "F-1.1" },
						},
					}) as unknown as JsonValue;
				}
				return guardsAnswer({ guards: { gate: guard() } }) as unknown as JsonValue;
			},
		});
		expect(screen.getByText("For every repo of this project")).toBeTruthy();
		const repo = screen.getByRole("region", { name: "udl" });
		expect(within(repo).getByText("Lint")).toBeTruthy();
		expect(within(repo).getByText(/passed/)).toBeTruthy();
		expect(within(repo).getByText(/12.5s/)).toBeTruthy();
		expect(within(repo).getByText(/F-1\.1/)).toBeTruthy();
	});

	it("says a repo row inherited from the project, and switching it off sets off there", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", guards: {}, last: {} })
					: guardsAnswer({ guards: { gate: guard() } })) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		expect(within(repo).getByText("from project")).toBeTruthy();
		fireEvent.click(within(repo).getByRole("button", { name: "Switch gate off" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: { project: "udl", repo: "udl", name: "gate", guard: "off" },
		});
	});

	it("hides every control from somebody who is not an admin", async () => {
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", guards: { gate: guard() }, may_change: false })
					: guardsAnswer({ guards: { gate: guard() }, may_change: false })) as unknown as JsonValue,
		});
		expect(screen.getAllByText("Make check").length).toBeGreaterThan(0);
		expect(screen.queryByRole("button", { name: /Add guard|Edit|Remove|Switch/ })).toBeNull();
	});

	it("adds a guard with the form's fields and keeps what was typed when saving fails", async () => {
		const fake = await drawn({
			orch_set_guard: () => {
				throw new Error("the server said no");
			},
		});
		fireEvent.click(screen.getByRole("button", { name: "Add guard" }));
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "format" } });
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "make fmt" } });
		fireEvent.change(screen.getByLabelText("Limit (minutes)"), { target: { value: "5" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("the server said no");
		expect((screen.getByLabelText("Command") as HTMLInputElement).value).toBe("make fmt");
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(true);
	});

	it("suggests the fitting defaults and changes nothing until Use these is clicked", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({
							repo: "udl",
							guards: {},
							defaults: { test: guard({ command: ["make", "test"], title: "Tests" }) },
						})
					: guardsAnswer({ guards: {} })) as unknown as JsonValue,
		});
		expect(screen.getByText("udl suggests these for this repo")).toBeTruthy();
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(false);
		fireEvent.click(screen.getByRole("button", { name: "Use these" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: {
				project: "udl",
				repo: "udl",
				name: "test",
				guard: expect.objectContaining({ command: ["make", "test"], title: "Tests" }),
			},
		});
	});

	it("shows why the defaults could not be read", async () => {
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", defaults_problem: "the host is away" })
					: guardsAnswer({ guards: {} })) as unknown as JsonValue,
		});
		expect(screen.getByText("the host is away")).toBeTruthy();
	});

	it("asks before removing a guard", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", guards: { gate: guard() } })
					: guardsAnswer({ guards: {} })) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		fireEvent.click(within(repo).getByRole("button", { name: "Remove gate" }));
		await settle();
		expect(fake.asked.length).toBe(1);
		expect(fake.calls).toContainEqual({
			name: "orch_remove_guard",
			request: { project: "udl", repo: "udl", name: "gate" },
		});
	});
});

describe("the guards page details", () => {
	it("shows a repo's switched-off guard as off, from project, with the project's command and no Remove", async () => {
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", guards: { gate: "off" } })
					: guardsAnswer({ guards: { gate: guard() } })) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		expect(within(repo).getByText("from project")).toBeTruthy();
		expect(within(repo).getByRole("button", { name: "Switch gate on" }).textContent).toBe("off");
		expect(within(repo).getByText("make check")).toBeTruthy();
		expect(within(repo).queryByRole("button", { name: "Remove gate" })).toBeNull();
	});

	it("refuses an open quote in the command form without calling the server", async () => {
		const fake = await drawn();
		fireEvent.click(screen.getByRole("button", { name: "Add guard" }));
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "fmt" } });
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "echo 'open" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("unclosed quote");
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(false);
	});
});

describe("the guards form names", () => {
	it("refuses adding a guard with a name that is already there", async () => {
		const fake = await drawn();
		fireEvent.click(screen.getByRole("button", { name: "Add guard" }));
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "gate" } });
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "make check" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("already there");
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(false);
	});

	it("keeps the name fixed when editing a project guard in a repo", async () => {
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", guards: {} })
					: guardsAnswer({ guards: { gate: guard() } })) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		fireEvent.click(within(repo).getByRole("button", { name: "Edit" }));
		await settle();
		expect((screen.getByLabelText("Name") as HTMLInputElement).disabled).toBe(true);
		expect(screen.getByText(/makes the repo's own version/)).toBeTruthy();
	});
});
