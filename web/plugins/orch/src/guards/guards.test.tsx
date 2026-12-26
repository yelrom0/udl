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

describe("the guards page controls", () => {
	it("shows an error when the projects cannot be read", async () => {
		await drawn({
			orch_list_projects: () => {
				throw new Error("no projects");
			},
		});
		expect(screen.getByRole("alert").textContent).toContain("no projects");
	});

	it("chooses a project when there is more than one, and loads the chosen one", async () => {
		const fake = await drawn(
			{
				orch_list_projects: { projects: [{ name: "udl" }, { name: "other" }] },
			},
			{},
		);
		const select = screen.getByLabelText("Project");
		fireEvent.change(select, { target: { value: "other" } });
		await settle();
		expect(fake.calls.some((one) => one.name === "orch_get_project")).toBe(true);
	});

	it("says nothing to change when there is no project chosen yet", async () => {
		await drawn({ orch_list_projects: { projects: [] } });
		expect(screen.getByLabelText("Project")).toBeTruthy();
	});

	it("edits a project guard, saves the form's fields, and cancels without saving", async () => {
		const fake = await drawn({
			orch_list_guards: () =>
				guardsAnswer({ guards: { gate: guard({ within: 5 }) } }) as unknown as JsonValue,
		});
		fireEvent.click(screen.getAllByRole("button", { name: "Edit" })[0] as HTMLElement);
		fireEvent.change(screen.getByLabelText("Title"), { target: { value: "New title" } });
		fireEvent.change(screen.getByLabelText("When it runs"), { target: { value: "request" } });
		fireEvent.click(screen.getByLabelText("Required"));
		fireEvent.change(screen.getByLabelText("Step"), { target: { value: "2" } });
		fireEvent.change(screen.getByLabelText("Memory (GiB)"), { target: { value: "2" } });
		fireEvent.change(screen.getByLabelText("Paths (one a line)"), {
			target: { value: "src/**\ntests/**" },
		});
		fireEvent.change(screen.getByLabelText("Environment (KEY=VALUE, one a line)"), {
			target: { value: "A=1\nB=two words" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(false);
		fireEvent.click(screen.getAllByRole("button", { name: "Edit" })[0] as HTMLElement);
		fireEvent.change(screen.getByLabelText("Title"), { target: { value: "New title" } });
		fireEvent.change(screen.getByLabelText("When it runs"), { target: { value: "request" } });
		fireEvent.click(screen.getByLabelText("Required"));
		fireEvent.change(screen.getByLabelText("Step"), { target: { value: "2" } });
		fireEvent.change(screen.getByLabelText("Memory (GiB)"), { target: { value: "2" } });
		fireEvent.change(screen.getByLabelText("Paths (one a line)"), {
			target: { value: "src/**\ntests/**" },
		});
		fireEvent.change(screen.getByLabelText("Environment (KEY=VALUE, one a line)"), {
			target: { value: "A=1\nB=two words" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: {
				project: "udl",
				name: "gate",
				guard: expect.objectContaining({
					title: "New title",
					on: "request",
					required: false,
					step: 2,
					memory: 2 * 1024 ** 3,
					paths: ["src/**", "tests/**"],
					env: { A: "1", B: "two words" },
				}),
			},
		});
	});

	it("switches a project guard off and on, and removes one", async () => {
		const fake = await drawn({
			orch_list_guards: () =>
				guardsAnswer({ guards: { gate: guard(), other: guard({ enabled: false }) } }) as never,
		});
		fireEvent.click(screen.getAllByRole("button", { name: "Switch gate off" })[0] as HTMLElement);
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: { project: "udl", name: "gate", guard: expect.objectContaining({ enabled: false }) },
		});
		fireEvent.click(screen.getAllByRole("button", { name: "Switch other on" })[0] as HTMLElement);
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: { project: "udl", name: "other", guard: expect.objectContaining({ enabled: true }) },
		});
		fireEvent.click(screen.getAllByRole("button", { name: "Remove gate" })[0] as HTMLElement);
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_remove_guard",
			request: { project: "udl", name: "gate" },
		});
	});

	it("switches a repo's own guard off and back on, and restores a default", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({
							repo: "udl",
							guards: { gate: guard({ command: ["make", "other"] }) },
							defaults: { gate: guard() },
						})
					: guardsAnswer({ guards: {} })) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		fireEvent.click(within(repo).getByRole("button", { name: "Switch gate off" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: {
				project: "udl",
				repo: "udl",
				name: "gate",
				guard: expect.objectContaining({ enabled: false }),
			},
		});
		fireEvent.click(within(repo).getByRole("button", { name: "Back to the default gate" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: { project: "udl", repo: "udl", name: "gate", guard: expect.any(Object) },
		});
	});

	it("switches an inherited guard back on by removing the repo's off", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", guards: { gate: "off" } })
					: guardsAnswer({ guards: { gate: guard() } })) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		fireEvent.click(within(repo).getByRole("button", { name: "Switch gate on" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_remove_guard",
			request: { project: "udl", repo: "udl", name: "gate" },
		});
	});

	it("shows a repo's read error in its own section while others stay", async () => {
		await drawn({
			orch_get_project: {
				project: { name: "udl" },
				repos: [{ name: "a" }, { name: "b", title: "" }],
			},
			orch_list_guards: (request: JsonObject) => {
				if (request.repo === "a") {
					throw new Error("a is unreadable");
				}
				return guardsAnswer({ guards: {} }) as never;
			},
		});
		expect(screen.getByText("a is unreadable")).toBeTruthy();
		expect(screen.getByRole("region", { name: "b" })).toBeTruthy();
	});

	it("refuses bad paths, env, limit and step in the form", async () => {
		const fake = await drawn();
		fireEvent.click(screen.getByRole("button", { name: "Add guard" }));
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "fmt" } });
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "make fmt" } });
		for (const [label, value] of [
			["Limit (minutes)", "0"],
			["Step", "x"],
			["Memory (GiB)", "-1"],
		] as const) {
			fireEvent.change(screen.getByLabelText(label), { target: { value } });
			fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
			await settle();
			expect(screen.getByRole("alert")).toBeTruthy();
			fireEvent.change(screen.getByLabelText(label), {
				target: { value: label === "Step" ? "1" : "" },
			});
		}
		fireEvent.change(screen.getByLabelText("Environment (KEY=VALUE, one a line)"), {
			target: { value: "NOEQUALS" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("=");
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(false);
	});

	it("adds a guard to a repo, edits its own, and reports a failed Use these", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({
							repo: "udl",
							guards: { gate: guard() },
							defaults: { test: guard({ command: ["make", "test"], title: "Tests" }) },
						})
					: guardsAnswer({ guards: {} })) as unknown as JsonValue,
			orch_set_guard: (request: JsonObject) => {
				if (request.name === "test") {
					throw new Error("could not save test");
				}
				return guardsAnswer({ repo: "udl" }) as never;
			},
		});
		const repo = screen.getByRole("region", { name: "udl" });
		fireEvent.click(within(repo).getByRole("button", { name: "Add guard to udl" }));
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "lint2" } });
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "make lint" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: {
				project: "udl",
				repo: "udl",
				name: "lint2",
				guard: expect.objectContaining({ command: ["make", "lint"] }),
			},
		});
		fireEvent.click(within(repo).getByRole("button", { name: "Use these" }));
		await settle();
		expect(fake.toasts.some((one) => one.message.includes("could not save test"))).toBe(true);
	});
});

describe("the guards form checks", () => {
	it("refuses an empty name, an empty command, a limit too large and a bad memory", async () => {
		const fake = await drawn();
		fireEvent.click(screen.getByRole("button", { name: "Add guard" }));
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("needs a name");
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "fmt" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("needs a command");
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "make fmt" } });
		fireEvent.change(screen.getByLabelText("Limit (minutes)"), { target: { value: "2000" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("1440");
		fireEvent.change(screen.getByLabelText("Limit (minutes)"), { target: { value: "" } });
		fireEvent.change(screen.getByLabelText("Memory (GiB)"), { target: { value: "nan" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("Memory");
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(false);
	});

	it("shows the project's last result on a repo row, and hides controls when the repo says no", async () => {
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({
							repo: "udl",
							guards: { gate: guard() },
							last: {},
							may_change: false,
						})
					: guardsAnswer({
							guards: { gate: guard() },
							last: {
								gate: { state: "passed", when: "2026-12-26T00:00:00Z", seconds: 3, task: "F-1" },
							},
						})) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		expect(within(repo).getByText(/passed/)).toBeTruthy();
		expect(within(repo).getByText(/F-1/)).toBeTruthy();
		expect(within(repo).queryByRole("button", { name: /Edit|Remove|Switch/ })).toBeNull();
	});

	it("shows a repo guard that is off with no project guard as off and no command", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({ repo: "udl", guards: { gate: "off" } })
					: guardsAnswer({ guards: {} })) as unknown as JsonValue,
		});
		const repo = screen.getByRole("region", { name: "udl" });
		expect(within(repo).getByRole("button", { name: "Switch gate on" }).textContent).toBe("off");
		fireEvent.click(within(repo).getByRole("button", { name: "Switch gate on" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_remove_guard",
			request: { project: "udl", repo: "udl", name: "gate" },
		});
	});
});

describe("the guards row actions", () => {
	it("edits a repo guard, reports a failed switch, and cancels a remove", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({
							repo: "udl",
							guards: { gate: guard() },
							defaults: { gate: guard({ title: "", command: ["make", "test"] }) },
						})
					: guardsAnswer({ guards: {} })) as unknown as JsonValue,
			orch_set_guard: () => {
				throw new Error("switch failed");
			},
		});
		fake.yes = false;
		const repo = screen.getByRole("region", { name: "udl" });
		fireEvent.click(within(repo).getByRole("button", { name: "Edit" }));
		fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Gate two" } });
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		fireEvent.click(within(repo).getByRole("button", { name: "Edit" }));
		fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Gate two" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: {
				project: "udl",
				repo: "udl",
				name: "gate",
				guard: expect.objectContaining({ title: "Gate two" }),
			},
		});
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		fireEvent.click(within(repo).getByRole("button", { name: "Switch gate off" }));
		await settle();
		expect(fake.toasts.some((one) => one.message.includes("switch failed"))).toBe(true);
		fireEvent.click(within(repo).getByRole("button", { name: "Remove gate" }));
		await settle();
		expect(fake.calls.some((one) => one.name === "orch_remove_guard")).toBe(false);
		expect(within(repo).getByText("Make check")).toBeTruthy();
	});
});

describe("the guards add forms", () => {
	it("cancels the project and repo add forms, refuses a repo name already there, and names a default", async () => {
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				(request.repo === "udl"
					? guardsAnswer({
							repo: "udl",
							guards: { gate: guard() },
							defaults: { test: guard({ title: "", command: ["make", "test"] }) },
						})
					: guardsAnswer({ guards: { gate: guard() } })) as unknown as JsonValue,
		});
		expect(screen.getByText("test")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Add guard" }));
		fireEvent.change(screen.getByLabelText("Title"), { target: { value: "Changed" } });
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		const repo = screen.getByRole("region", { name: "udl" });
		fireEvent.click(within(repo).getByRole("button", { name: "Add guard to udl" }));
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "gate" } });
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "make gate" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("already there");
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		expect(fake.calls.some((one) => one.name === "orch_set_guard")).toBe(false);
	});
});

describe("the guards answers", () => {
	it("skips a guard with no command, an empty last state, and reads sparse fields", async () => {
		await drawn({
			orch_list_guards: () =>
				guardsAnswer({
					guards: {
						empty: { command: [] },
						sparse: { command: ["make", "x"], env: { A: 1 }, paths: ["", "src/**"] },
					},
					defaults: { empty: { command: [] }, other: { command: ["make", "y"] } },
					last: { empty: { state: "" }, sparse: { state: "passed" } },
				}) as unknown as JsonValue,
		});
		expect(screen.getAllByText("sparse").length).toBeGreaterThan(0);
		expect(screen.queryByText("empty")).toBeNull();
	});
});

describe("container guards in the form", () => {
	it("chooses a container and needs an image", async () => {
		const fake = await drawn();
		fireEvent.click(screen.getByRole("button", { name: "Add guard" }));
		fireEvent.change(screen.getByLabelText("Name"), { target: { value: "box" } });
		fireEvent.change(screen.getByLabelText("Command"), { target: { value: "make test" } });
		fireEvent.change(screen.getByLabelText("Where it runs"), { target: { value: "container" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(screen.getByRole("alert").textContent).toContain("image");
		fireEvent.change(screen.getByLabelText("Image"), { target: { value: "python:3.12" } });
		fireEvent.click(screen.getByRole("button", { name: "Save guard" }));
		await settle();
		expect(fake.calls).toContainEqual({
			name: "orch_set_guard",
			request: {
				project: "udl",
				name: "box",
				guard: expect.objectContaining({ run_in: "container", image: "python:3.12" }),
			},
		});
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

describe("checking for a newer image", () => {
	it("asks only on the button and says when a newer one is out", async () => {
		const containerGuard = guard({
			run_in: "container",
			image: "python@sha256:" + "a".repeat(64),
		});
		const fake = await drawn({
			orch_list_guards: (request: JsonObject) =>
				guardsAnswer({
					...(request.repo === "udl" ? { repo: "udl", guards: { gate: containerGuard } } : {}),
				}) as unknown as JsonValue,
			orch_check_guard_image: { newer: true, problem: null },
		});
		const buttons = screen.getAllByRole("button", { name: "Check for a newer image" });
		const button = buttons[0];
		expect(button).toBeTruthy();
		if (button) {
			fireEvent.click(button);
		}
		await settle();
		expect(await screen.findByText("a newer one is out")).toBeTruthy();
		expect(fake.calls.some((one) => one.name === "orch_check_guard_image")).toBe(true);
	});

	it("says up to date, or the problem when the registry cannot be asked", async () => {
		const containerGuard = guard({
			run_in: "container",
			image: "python@sha256:" + "a".repeat(64),
		});
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				guardsAnswer({
					...(request.repo === "udl" ? { repo: "udl", guards: { gate: containerGuard } } : {}),
				}) as unknown as JsonValue,
			orch_check_guard_image: { newer: false, problem: null },
		});
		const button = screen.getAllByRole("button", { name: "Check for a newer image" })[0];
		expect(button).toBeTruthy();
		if (button) {
			fireEvent.click(button);
		}
		await settle();
		expect(await screen.findByText("up to date")).toBeTruthy();
	});

	it("hides the button from somebody who may not change the guard", async () => {
		const containerGuard = guard({
			run_in: "container",
			image: "python@sha256:" + "a".repeat(64),
		});
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				guardsAnswer({
					may_change: false,
					...(request.repo === "udl" ? { repo: "udl", guards: { gate: containerGuard } } : {}),
				}) as unknown as JsonValue,
		});
		expect(screen.queryByRole("button", { name: "Check for a newer image" })).toBeNull();
	});

	it("shows the problem the server gives", async () => {
		const containerGuard = guard({
			run_in: "container",
			image: "python@sha256:" + "a".repeat(64),
		});
		await drawn({
			orch_list_guards: (request: JsonObject) =>
				guardsAnswer({
					...(request.repo === "udl" ? { repo: "udl", guards: { gate: containerGuard } } : {}),
				}) as unknown as JsonValue,
			orch_check_guard_image: { newer: false, problem: "registry unreachable" },
		});
		const button = screen.getAllByRole("button", { name: "Check for a newer image" })[0];
		expect(button).toBeTruthy();
		if (button) {
			fireEvent.click(button);
		}
		await settle();
		expect(await screen.findByText("registry unreachable")).toBeTruthy();
	});
});
