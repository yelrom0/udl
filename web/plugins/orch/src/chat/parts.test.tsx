/**
 * The chat's parts on their own (29.12): the header's picker and its line, the permission card,
 * the new-chat form and the transcript's empty and queued cases.
 */

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JsonObject } from "@udl/ui-sdk";
import { useEffect, useState } from "react";
import { describe, expect, it, vi } from "vitest";
import { chatOf, type Runner } from "../model";
import { chatRunnersStore } from "../stores/runners";
import { fakeCtx, settle } from "../testing/fake";
import { Chats, Context } from "./header";
import { NewChat } from "./new";
import { Permission } from "./permission";
import { Transcript } from "./transcript";

/** The chat as `orch_chat_get` answers it. */
function chat(over: JsonObject = {}): ReturnType<typeof chatOf> {
	return chatOf({
		id: "c-1",
		owner: "user:claude",
		runner: "claude-code",
		model: "claude-opus-5-5",
		host: "local",
		directory: "/work/udl",
		state: "idle",
		title: "why is the queue stuck?",
		events: [],
		total: 0,
		...over,
	});
}

/** An installed harness, as `orch_list_runners` answers one. */
function runner(over: Partial<Runner> = {}): Runner {
	return {
		host: "local",
		runner: "claude-code",
		installed: true,
		signed_in: true,
		version: "2.0.0",
		models: [{ id: "claude-opus-5-5", name: "Claude Opus 5.5" }],
		sign_ins: [],
		problems: [],
		...over,
	};
}

describe("the header's line", () => {
	it("says the runner when no model was asked for", () => {
		render(<Context chat={chat({ model: "" })} />);

		expect(screen.getByText("claude-code")).toBeTruthy();
	});
});

describe("the chats a person has", () => {
	it("are nothing to pick from when there are none", () => {
		const { container } = render(
			<Chats
				chat={{
					chats: [],
					chat: null,
					loaded: true,
					error: null,
					readError: null,
					refresh: async () => {},
					pick: async () => {},
					draft: async () => {},
					start: async () => {},
					send: async () => {},
					answer: async () => {},
					end: async () => {},
				}}
			/>,
		);

		expect(container.textContent).toBe("");
	});

	it("offer a new one when none is drawn, and none otherwise", () => {
		const pick = vi.fn(async () => {});
		const view = {
			chats: [chat(), chat({ id: "c-2", title: "" })],
			chat: null,
			loaded: true,
			error: null,
			readError: null,
			refresh: async () => {},
			pick,
			draft: async () => {},
			start: async () => {},
			send: async () => {},
			answer: async () => {},
			end: async () => {},
		};
		const { rerender } = render(<Chats chat={view} />);

		expect(screen.getByRole("option", { name: "A new chat" })).toBeTruthy();
		// (A chat with no title yet is its harness.)
		expect(screen.getByRole("option", { name: "claude-code" })).toBeTruthy();
		fireEvent.change(screen.getByLabelText("Chats"), { target: { value: "c-2" } });
		expect(pick).toHaveBeenCalledWith("c-2");

		rerender(<Chats chat={{ ...view, chat: chat() }} />);
		expect(screen.queryByRole("option", { name: "A new chat" })).toBeNull();
	});
});

describe("the permission card", () => {
	it("is nothing when nothing is waiting", () => {
		const { container } = render(<Permission chat={chat()} onAnswer={async () => {}} />);

		expect(container.textContent).toBe("");
	});

	it("says what a tool wants in JSON when it is not a command, and can be gone back from", () => {
		const onAnswer = vi.fn(async () => {});
		const asked = chat({
			permission: {
				id: "p-1",
				tool: "Edit",
				input: { file_path: "README.md" },
				state: "pending",
			},
		});
		render(<Permission chat={asked} onAnswer={onAnswer} />);

		expect(screen.getByText(/file_path/)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Deny" }));
		fireEvent.click(screen.getByRole("button", { name: "Back" }));

		expect(screen.getByRole("button", { name: "Allow once" })).toBeTruthy();
		expect(onAnswer).not.toHaveBeenCalled();
	});

	it("allows once", async () => {
		const onAnswer = vi.fn(async () => {});
		const asked = chat({
			permission: { id: "p-1", tool: "Bash", input: { command: "ls" }, state: "pending" },
		});
		render(<Permission chat={asked} onAnswer={onAnswer} />);

		fireEvent.click(screen.getByRole("button", { name: "Allow once" }));

		expect(onAnswer).toHaveBeenCalledWith("p-1", "allow_once", "");
	});
});

describe("a new chat", () => {
	it("says no harness is installed, and cannot start", () => {
		render(<NewChat runners={[]} started onStart={async () => {}} />);

		expect(screen.getByRole("option", { name: "No harness is installed" })).toBeTruthy();
		expect(screen.getByRole("option", { name: "local" })).toBeTruthy();
		expect(
			(screen.getByRole("button", { name: "Start the chat" }) as HTMLButtonElement).disabled,
		).toBe(true);
	});

	it("takes the first installed harness, and its models", () => {
		render(
			<NewChat
				runners={[
					runner({ installed: false, runner: "codex" }),
					runner({
						models: [
							{ id: "claude-opus-5-5", name: "Claude Opus 5.5" },
							{ id: "bare", name: "" },
						],
					}),
				]}
				started
				onStart={async () => {}}
			/>,
		);

		expect((screen.getByLabelText("Harness") as HTMLSelectElement).value).toBe("local/claude-code");
		expect(screen.getByRole("option", { name: "Claude Opus 5.5" })).toBeTruthy();
		expect(screen.getByRole("option", { name: "bare" })).toBeTruthy();
	});

	it("starts with the model a person picked", async () => {
		const onStart = vi.fn(async () => {});
		render(<NewChat runners={[runner()]} started onStart={onStart} />);

		fireEvent.change(screen.getByLabelText("Model"), {
			target: { value: "claude-opus-5-5" },
		});
		fireEvent.change(screen.getByLabelText("Folder"), { target: { value: "/work/udl" } });
		fireEvent.click(screen.getByRole("button", { name: "Start the chat" }));

		expect(onStart).toHaveBeenCalledWith({
			runner: "claude-code",
			host: "local",
			directory: "/work/udl",
			model: "claude-opus-5-5",
		});
	});

	it("chooses a sign-in and remembers the last one", async () => {
		localStorage.clear();
		const onStart = vi.fn(async () => {});
		const signIns = [
			{ name: "Default", signed_in: true },
			{ name: "Work", signed_in: true },
			{ name: "Personal", signed_in: true },
		];
		const first = render(
			<NewChat runners={[runner({ sign_ins: signIns })]} started onStart={onStart} />,
		);
		expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Default");
		fireEvent.change(screen.getByLabelText("Sign-in"), { target: { value: "Work" } });
		fireEvent.change(screen.getByLabelText("Folder"), { target: { value: "/work/udl" } });
		fireEvent.click(screen.getByRole("button", { name: "Start the chat" }));
		expect(onStart).toHaveBeenCalledWith(
			expect.objectContaining({ sign_in: "Work", directory: "/work/udl" }),
		);
		first.unmount();
		render(<NewChat runners={[runner({ sign_ins: signIns })]} started onStart={onStart} />);
		expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Work");
	});

	it("starts on the first signed-in sign-in, and lists the others disabled (62.19)", async () => {
		localStorage.clear();
		const onStart = vi.fn(async () => {});
		render(
			<NewChat
				runners={[
					runner({
						sign_ins: [
							{ name: "Default", signed_in: false },
							{ name: "Work", signed_in: true },
							{ name: "Personal", signed_in: false },
						],
					}),
				]}
				started
				onStart={onStart}
			/>,
		);

		expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Work");
		const personal = screen.getByRole("option", {
			name: "Personal (not signed in)",
		}) as HTMLOptionElement;
		expect(personal.disabled).toBe(true);
		const fallback = screen.getByRole("option", {
			name: "Default (not signed in)",
		}) as HTMLOptionElement;
		expect(fallback.disabled).toBe(true);
		fireEvent.change(screen.getByLabelText("Folder"), { target: { value: "/work/udl" } });
		fireEvent.click(screen.getByRole("button", { name: "Start the chat" }));
		expect(onStart).toHaveBeenCalledWith(
			expect.objectContaining({ sign_in: "Work", directory: "/work/udl" }),
		);
	});

	it("prefers the remembered sign-in only when it is signed in (62.19)", () => {
		localStorage.clear();
		localStorage.setItem("udl.orch.sign-in:local:claude-code", "Personal");
		const first = render(
			<NewChat
				runners={[
					runner({
						sign_ins: [
							{ name: "Default", signed_in: true },
							{ name: "Work", signed_in: true },
							{ name: "Personal", signed_in: false },
						],
					}),
				]}
				started
				onStart={async () => {}}
			/>,
		);
		expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Default");
		first.unmount();

		localStorage.setItem("udl.orch.sign-in:local:claude-code", "Work");
		render(
			<NewChat
				runners={[
					runner({
						sign_ins: [
							{ name: "Default", signed_in: true },
							{ name: "Work", signed_in: true },
						],
					}),
				]}
				started
				onStart={async () => {}}
			/>,
		);
		expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Work");
	});

	it("does not offer a sign-in the person may not use (62.19)", () => {
		localStorage.clear();
		render(
			<NewChat
				runners={[runner({ sign_ins: [{ name: "Work", signed_in: true }] })]}
				started
				onStart={async () => {}}
			/>,
		);

		expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Work");
		expect(screen.queryByRole("option", { name: "Default" })).toBeNull();
	});

	it("takes Default as today when the answer has no sign-in rows (62.19)", () => {
		localStorage.clear();
		localStorage.setItem("udl.orch.sign-in:local:claude-code", "Work");
		render(<NewChat runners={[runner()]} started onStart={async () => {}} />);

		expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Default");
		expect((screen.getByRole("option", { name: "Default" }) as HTMLOptionElement).disabled).toBe(
			false,
		);
	});

	it("picks another harness, and forgets the model of the one before", () => {
		render(
			<NewChat
				runners={[
					runner(),
					runner({ runner: "codex", models: [{ id: "gpt-5.5", name: "GPT-5.5" }] }),
				]}
				started
				onStart={async () => {}}
			/>,
		);

		fireEvent.change(screen.getByLabelText("Model"), { target: { value: "claude-opus-5-5" } });
		fireEvent.change(screen.getByLabelText("Harness"), { target: { value: "local/codex" } });

		expect((screen.getByLabelText("Model") as HTMLSelectElement).value).toBe("");
		expect(screen.getByRole("option", { name: "GPT-5.5" })).toBeTruthy();
	});

	it("offers the same harness on two machines, and starts on the one chosen (62.19)", async () => {
		const onStart = vi.fn(async () => {});
		render(
			<NewChat
				runners={[runner({ host: "local" }), runner({ host: "jeff-wiggle" })]}
				started
				onStart={onStart}
			/>,
		);

		expect(screen.getByRole("option", { name: "claude-code on local" })).toBeTruthy();
		expect(screen.getByRole("option", { name: "claude-code on jeff-wiggle" })).toBeTruthy();
		fireEvent.change(screen.getByLabelText("Harness"), {
			target: { value: "jeff-wiggle/claude-code" },
		});
		fireEvent.change(screen.getByLabelText("Folder"), { target: { value: "/work/udl" } });
		fireEvent.click(screen.getByRole("button", { name: "Start the chat" }));

		expect(onStart).toHaveBeenCalledWith(
			expect.objectContaining({ runner: "claude-code", host: "jeff-wiggle" }),
		);
	});

	it("reads until a harness is installed, even when another machine answered empty (45.38)", async () => {
		let installedB = false;
		const fake = fakeCtx((name, request) => {
			if (name === "list_hosts") return { hosts: [{ name: "a" }, { name: "b" }] };
			if (request.host === "a") return { items: [], problems: [] };
			return installedB
				? {
						items: [
							{
								host: "b",
								runner: "codex",
								health: { installed: true, signed_in: true, version: "2.0.0" },
								models: [],
							},
						],
						problems: [],
					}
				: {
						items: [
							{
								host: "b",
								runner: "codex",
								health: { installed: false, signed_in: false, detail: "still being read" },
								models: [],
							},
						],
						problems: [],
						renewing: true,
					};
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();
		const Live = () => {
			const [state, setState] = useState(loaded.store.getState());
			useEffect(() => loaded.store.subscribe(setState), []);
			return <NewChat runners={state.items} started={state.loaded} onStart={async () => {}} />;
		};
		render(<Live />);
		expect(screen.getByRole("option", { name: "Reading the harnesses…" })).toBeTruthy();
		installedB = true;
		await loaded.refresh();
		await waitFor(() => {
			expect((screen.getByLabelText("Harness") as HTMLSelectElement).value).toBe("b/codex");
		});
		loaded.stop();
	});

	it("keeps the picked harness in every state of a renewal (45.38)", async () => {
		let renewal = false;
		const release: { done?: () => void } = {};
		let gate: Promise<void> | null = null;
		const fake = fakeCtx(async (name, request) => {
			if (name === "list_hosts") return { hosts: [{ name: "local" }, { name: "jeff-wiggle" }] };
			if (renewal) {
				gate ??= new Promise<void>((done) => {
					release.done = done;
				});
				await gate;
			}
			const host = request.host as string;
			return {
				items: [
					{
						host,
						runner: host === "jeff-wiggle" ? "codex" : "claude-code",
						health: { installed: true, signed_in: true, version: "2.0.0" },
						models: [],
					},
				],
				problems: [],
			};
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();
		const Live = () => {
			const [state, setState] = useState(loaded.store.getState());
			useEffect(() => loaded.store.subscribe(setState), []);
			return <NewChat runners={state.items} started={state.loaded} onStart={async () => {}} />;
		};
		render(<Live />);
		fireEvent.change(screen.getByLabelText("Harness"), {
			target: { value: "jeff-wiggle/codex" },
		});
		renewal = true;
		const refreshing = loaded.refresh();
		await settle();
		expect((screen.getByLabelText("Harness") as HTMLSelectElement).value).toBe("jeff-wiggle/codex");
		expect(release.done).toBeDefined();
		release.done?.();
		await refreshing;
		await waitFor(() => {
			expect((screen.getByLabelText("Harness") as HTMLSelectElement).value).toBe(
				"jeff-wiggle/codex",
			);
		});
		loaded.stop();
	});

	it("keeps the chosen harness when the list renews and reorders (45.38)", () => {
		const local = runner({ host: "local" });
		const remote = runner({ host: "jeff-wiggle" });
		const view = render(<NewChat runners={[local, remote]} started onStart={async () => {}} />);
		fireEvent.change(screen.getByLabelText("Harness"), {
			target: { value: "jeff-wiggle/claude-code" },
		});
		view.rerender(
			<NewChat
				runners={[runner({ host: "other" }), remote, local]}
				started
				onStart={async () => {}}
			/>,
		);
		expect((screen.getByLabelText("Harness") as HTMLSelectElement).value).toBe(
			"jeff-wiggle/claude-code",
		);
	});

	it("starts on the last chat's machine and harness, else the first signed in (62.19)", () => {
		const runners = [
			runner({ host: "local", runner: "codex", signed_in: false }),
			runner({ host: "jeff-wiggle", runner: "claude-code" }),
			runner({ host: "jeff-wiggle", runner: "codex" }),
		];
		const first = render(<NewChat runners={runners} started onStart={async () => {}} />);
		expect((screen.getByLabelText("Harness") as HTMLSelectElement).value).toBe(
			"jeff-wiggle/claude-code",
		);
		first.unmount();
		render(
			<NewChat
				runners={runners}
				started
				last={{ host: "jeff-wiggle", runner: "codex" }}
				onStart={async () => {}}
			/>,
		);
		expect((screen.getByLabelText("Harness") as HTMLSelectElement).value).toBe("jeff-wiggle/codex");
	});

	it("lists a harness that is not signed in, cannot be chosen, and links to Machines (62.19)", () => {
		render(
			<NewChat
				runners={[runner({ host: "jeff-wiggle", signed_in: false })]}
				started
				onStart={async () => {}}
			/>,
		);

		const option = screen.getByRole("option", {
			name: "claude-code on jeff-wiggle (not signed in)",
		}) as HTMLOptionElement;
		expect(option.disabled).toBe(true);
		expect(
			(screen.getByRole("button", { name: "Start the chat" }) as HTMLButtonElement).disabled,
		).toBe(true);
		expect(screen.getByRole("link", { name: "Machines" }).getAttribute("href")).toContain(
			"/ui/p/orch/",
		);
	});

	it("says no harness is installed only once every machine answered, and links to Machines (62.19)", () => {
		const { rerender } = render(<NewChat runners={[]} started={false} onStart={async () => {}} />);

		expect(screen.getByRole("option", { name: "Reading the harnesses…" })).toBeTruthy();
		expect(screen.queryByText("No harness is installed")).toBeNull();
		rerender(<NewChat runners={[]} started onStart={async () => {}} />);
		expect(screen.getByRole("option", { name: "No harness is installed" })).toBeTruthy();
		expect(screen.getByRole("link", { name: "Machines" }).getAttribute("href")).toContain(
			"/ui/p/orch/",
		);
	});

	it("says no harness is available when a machine could not be asked (62.19)", () => {
		render(
			<NewChat
				runners={[runner({ installed: false, problems: ["udl could not ask it: no route"] })]}
				started
				onStart={async () => {}}
			/>,
		);

		expect(screen.getByRole("option", { name: "No harness is available" })).toBeTruthy();
		expect(screen.queryByText("No harness is installed")).toBeNull();
	});

	it("names a machine that could not be asked, one line per reason (62.19)", () => {
		render(
			<NewChat
				runners={[
					runner({ host: "local" }),
					runner({
						host: "local",
						runner: "codex",
						installed: true,
						problems: ["a doctor warning"],
					}),
					runner({
						host: "jeff-wiggle",
						installed: false,
						problems: ["udl could not ask it: no route to host", "its doctor crashed"],
					}),
					runner({
						host: "jeff-wiggle",
						runner: "codex",
						installed: false,
						problems: ["its doctor crashed"],
					}),
				]}
				started
				problems={[
					"jeff-wiggle: no route to host",
					"jeff-wiggle: no route to host",
					"jeff-wiggle: udl could not ask it: no route to host",
				]}
				onStart={async () => {}}
			/>,
		);

		const line = screen.getByText(/Some machines could not be asked/);
		expect(line.textContent).toContain("jeff-wiggle: no route to host");
		expect(line.textContent).toContain("jeff-wiggle: udl could not ask it: no route to host");
		expect(line.textContent).toContain("jeff-wiggle: its doctor crashed");
		expect(line.textContent).not.toContain("a doctor warning");
		expect(line.textContent?.split("jeff-wiggle: its doctor crashed")).toHaveLength(2);
	});

	it("takes the default sign-in when this browser keeps nothing (62.12, 62.19)", () => {
		const read = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => {
			throw new Error("private mode");
		});
		try {
			render(<NewChat runners={[runner()]} started onStart={async () => {}} />);
			expect((screen.getByLabelText("Sign-in") as HTMLSelectElement).value).toBe("Default");
		} finally {
			read.mockRestore();
		}
	});

	it("changes machine, model and sign-in together, and starts with the model chosen (62.19)", async () => {
		localStorage.clear();
		const onStart = vi.fn(async () => {});
		render(
			<NewChat
				runners={[
					runner({ host: "local", runner: "codex", models: [{ id: "gpt-5.5", name: "GPT-5.5" }] }),
					runner({
						host: "jeff-wiggle",
						sign_ins: [
							{ name: "Default", signed_in: true },
							{ name: "Work", signed_in: true },
							{ name: "Personal", signed_in: true },
						],
					}),
				]}
				started
				onStart={onStart}
			/>,
		);

		fireEvent.change(screen.getByLabelText("Host"), { target: { value: "local" } });
		fireEvent.change(screen.getByLabelText("Model"), { target: { value: "gpt-5.5" } });
		fireEvent.change(screen.getByLabelText("Folder"), { target: { value: "/work/udl" } });
		fireEvent.click(screen.getByRole("button", { name: "Start the chat" }));
		expect(onStart).toHaveBeenCalledWith(
			expect.objectContaining({ runner: "codex", host: "local", model: "gpt-5.5" }),
		);

		await waitFor(() => {
			expect(
				(screen.getByRole("button", { name: "Start the chat" }) as HTMLButtonElement).disabled,
			).toBe(false);
		});
		fireEvent.change(screen.getByLabelText("Host"), { target: { value: "jeff-wiggle" } });
		fireEvent.change(screen.getByLabelText("Sign-in"), { target: { value: "Work" } });
		fireEvent.click(screen.getByRole("button", { name: "Start the chat" }));
		await waitFor(() => {
			expect(onStart).toHaveBeenLastCalledWith(
				expect.objectContaining({
					runner: "claude-code",
					host: "jeff-wiggle",
					sign_in: "Work",
				}),
			);
		});
	});

	it("starts nothing when no harness can be chosen (62.19)", () => {
		const onStart = vi.fn(async () => {});
		render(<NewChat runners={[runner({ signed_in: false })]} started onStart={onStart} />);

		fireEvent.change(screen.getByLabelText("Harness"), { target: { value: "" } });
		fireEvent.change(screen.getByLabelText("Host"), { target: { value: "local" } });
		fireEvent.submit(screen.getByLabelText("A new chat"));
		expect(onStart).not.toHaveBeenCalled();
	});
});

describe("the transcript", () => {
	it("says nothing has been said yet", () => {
		render(<Transcript chat={chat()} />);

		expect(screen.getByText("Nothing said yet.")).toBeTruthy();
	});

	it("says the last thing said when the page of events has none of it", () => {
		render(<Transcript chat={chat({ last_text: "Hello." })} />);

		expect(screen.getByText("Hello.")).toBeTruthy();
	});

	it("says one thing is waiting its turn, and then more than one", () => {
		const { rerender } = render(<Transcript chat={chat({ pending: 1 })} />);
		expect(screen.getByText("1 more waiting its turn")).toBeTruthy();

		rerender(<Transcript chat={chat({ pending: 2 })} />);
		expect(screen.getByText("2 more waiting their turn")).toBeTruthy();
	});

	it("draws a tool that is still running as one", () => {
		render(
			<Transcript
				chat={chat({
					events: [{ kind: "tool_started", name: "Bash", summary: "pnpm test" }],
				})}
			/>,
		);

		const line = screen.getByText("Bash").closest("details");
		expect(line).not.toBeNull();
		expect(within(line as HTMLElement).getByText("Still running.")).toBeTruthy();
	});

	it("draws the model's answer as markdown and not as a warning", () => {
		render(
			<Transcript
				chat={chat({
					events: [{ kind: "text_delta", text: "**Bold** answer\n\n- one\n- two" }],
				})}
			/>,
		);

		expect(screen.getByText("Bold").tagName).toBe("STRONG");
		expect(screen.getAllByRole("listitem")).toHaveLength(2);
		expect(document.querySelector(".text-warning")).toBeNull();
	});

	it("draws a tool that failed as one that failed", () => {
		render(
			<Transcript
				chat={chat({
					events: [
						{ kind: "tool_started", name: "Edit", summary: "README.md" },
						{ kind: "tool_finished", name: "Edit", ok: false },
					],
				})}
			/>,
		);

		expect(screen.getByText("failed")).toBeTruthy();
		expect(screen.getByText("It failed.")).toBeTruthy();
	});
});
