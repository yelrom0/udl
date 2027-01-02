/**
 * The chat's parts on their own (29.12): the header's picker and its line, the permission card,
 * the new-chat form and the transcript's empty and queued cases.
 */

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JsonObject } from "@udl/ui-sdk";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { chatOf } from "../model";
import { keepPick } from "../stores/chatModels";
import { clearKept } from "../stores/kept";
import { fakeCtx } from "../testing/fake";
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

/** What udl answers a chat can be started with (45.66). */
const MODELS: JsonObject = {
	groups: [
		{
			kind: "subscription",
			title: "Claude Code",
			runner: "claude-code",
			host: "jeff-wiggle",
			plan: "Max",
			ready: true,
			choices: [
				{ name: "Claude Code's own choice", model: "", providers: [], costs_money: false },
				{ name: "Opus", model: "opus", providers: [], costs_money: false },
			],
		},
		{
			kind: "service",
			title: "OpenRouter",
			ready: true,
			choices: [
				{ name: "moonshot/kimi", model: "moonshot/kimi", providers: ["router"], costs_money: true },
			],
		},
	],
	problems: [],
};

/** The form, and what it started. */
function form(answer: JsonObject = MODELS) {
	const onStart = vi.fn(async () => {});
	render(<NewChat ctx={fakeCtx(() => answer).ctx} onStart={onStart} />);
	const start = () => screen.getByRole("button", { name: "Start the chat" }) as HTMLButtonElement;
	const choose = (name: string) => {
		fireEvent.click(screen.getByRole("button", { name: /^Model: / }));
		fireEvent.click(screen.getByText(name));
	};
	return { onStart, start, choose };
}

beforeEach(() => {
	localStorage.clear();
	clearKept();
});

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

describe("a new chat (45.66)", () => {
	it("cannot start while there is nothing to choose", async () => {
		const { start, onStart } = form({ groups: [], problems: [] });

		await screen.findByRole("button", { name: "Model: Choose a model" });
		expect(start().disabled).toBe(true);
		fireEvent.submit(screen.getByLabelText("A new chat"));
		expect(onStart).not.toHaveBeenCalled();
	});

	it("starts with the subscription, in a folder of its own", async () => {
		const { start, onStart } = form();
		await screen.findByRole("button", { name: "Model: Claude Code's own choice" });

		expect(screen.queryByLabelText("Folder")).toBeNull();
		fireEvent.click(start());

		expect(onStart).toHaveBeenCalledWith({
			runner: "claude-code",
			host: "jeff-wiggle",
			directory: "",
			model: "",
		});
		await waitFor(() => {
			expect(start().disabled).toBe(false);
		});
	});

	it("starts in the folder a person chose, on the machine it says", async () => {
		const { start, onStart, choose } = form();
		await screen.findByRole("button", { name: "Model: Claude Code's own choice" });
		choose("Claude Code · Opus");
		fireEvent.click(screen.getByRole("button", { name: "Choose a folder" }));
		expect(screen.getByText("Folder on jeff-wiggle")).toBeTruthy();
		fireEvent.change(screen.getByLabelText("Folder"), { target: { value: " /work/udl " } });
		fireEvent.click(start());

		expect(onStart).toHaveBeenCalledWith({
			runner: "claude-code",
			host: "jeff-wiggle",
			directory: "/work/udl",
			model: "opus",
		});
		await waitFor(() => {
			expect(start().disabled).toBe(false);
		});
	});

	it("starts a model of a service through its connection, and says it only reads", async () => {
		const { start, onStart, choose } = form();
		await screen.findByRole("button", { name: "Model: Claude Code's own choice" });
		choose("moonshot/kimi");

		expect(screen.getByText(/changes nothing/)).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Choose a folder" })).toBeNull();
		fireEvent.click(start());

		expect(onStart).toHaveBeenCalledWith({
			provider: "router",
			host: "local",
			directory: "",
			model: "moonshot/kimi",
		});
		await waitFor(() => {
			expect(start().disabled).toBe(false);
		});
	});

	it("begins with the one used last", async () => {
		keepPick({ runner: "", host: "", provider: "router", model: "moonshot/kimi" });
		form();

		expect(await screen.findByRole("button", { name: "Model: moonshot/kimi" })).toBeTruthy();
	});

	it("calls udl's own machine that", async () => {
		const [own] = MODELS.groups as JsonObject[];
		form({ groups: [{ ...own, host: "local" }], problems: [] });
		fireEvent.click(await screen.findByRole("button", { name: "Choose a folder" }));

		expect(screen.getByText("Folder on udl's own machine")).toBeTruthy();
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
