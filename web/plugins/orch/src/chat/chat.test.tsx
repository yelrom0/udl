/**
 * The chat's panel (29.12): the transcript, what a chat's harness is waiting on, the composer,
 * and the header that starts, picks, pops out and closes it.
 */

import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JsonObject, PanelProps } from "@udl/ui-sdk";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { setCurrentAbout, setPlace } from "../chatLink";
import { fakeCtx } from "../testing/fake";
import { ChatPanel } from "./chat";

/** The chat as `orch_chat_get` answers it, with one turn said and answered. */
function chat(over: JsonObject = {}): JsonObject {
	return {
		id: "c-1",
		owner: "user:claude",
		runner: "claude-code",
		model: "claude-opus-5-5",
		permission_mode: "manual",
		host: "local",
		directory: "/work/udl",
		state: "idle",
		title: "why is the queue stuck?",
		turns: 1,
		tokens_in: 1200,
		tokens_out: 300,
		cost: "0.42",
		last_text: "Hello.",
		pending: 0,
		permission: null,
		events: [
			{ kind: "said", text: "why is the queue stuck?" },
			{ kind: "text_delta", text: "Hello" },
			{ kind: "text_delta", text: " — the queue is fine." },
			{ kind: "turn_ended", reason: "done" },
		],
		total: 4,
		...over,
	};
}

/** A permission waiting on the person, as the chat's answer carries it. */
const ASKED: JsonObject = {
	id: "p-1",
	tool: "Bash",
	input: { command: "git rebase origin/main" },
	state: "pending",
	message: "",
	allowed_for_chat: false,
	asked_at: "2026-11-24T10:04:00Z",
};

/** The harnesses as `orch_list_runners` answers them (25.11). */
const RUNNERS: JsonObject = {
	items: [
		{
			host: "local",
			runner: "claude-code",
			health: { installed: true, signed_in: true, version: "2.0.0" },
			models: [{ id: "claude-opus-5-5", name: "Claude Opus 5.5" }],
		},
		{
			host: "local",
			runner: "codex",
			health: { installed: false, signed_in: false, version: "" },
			models: [],
		},
	],
	problems: [],
};

/** The panel's props: a fake context, and Close and Pop out recorded. */
function panel(answer: (name: string, request: JsonObject) => JsonObject) {
	const fake = fakeCtx(async (name, request) => answer(name, request));
	const close = vi.fn();
	const popOut = vi.fn();
	const props: PanelProps & { ctx: typeof fake.ctx } = {
		open: true,
		close,
		popOut,
		ctx: fake.ctx,
	};
	return { fake, close, popOut, props };
}

/** What udl answers for a chat with nothing else going on. */
function answered(over: JsonObject = {}) {
	return (name: string): JsonObject => {
		if (name === "orch_chat_list") {
			return { items: [chat()] };
		}
		if (name === "orch_list_runners") {
			return RUNNERS;
		}
		if (name.startsWith("orch_list_")) {
			return { items: [] };
		}
		return chat(over);
	};
}

beforeEach(() => {
	localStorage.clear();
	setCurrentAbout(null);
});

describe("the chat's panel", () => {
	it("draws what the person said on the right, and the answer under it", async () => {
		const { props } = panel(answered());

		render(<ChatPanel {...props} />);

		const transcript = await screen.findByLabelText("Transcript");
		expect(within(transcript).getByText("why is the queue stuck?")).toBeTruthy();
		expect(within(transcript).getByText(/the queue is fine/)).toBeTruthy();
	});

	it("says the model, where it runs, its folder and whose it is", async () => {
		const { props } = panel(answered());

		render(<ChatPanel {...props} />);

		const line = await screen.findByRole("link", { name: "claude-opus-5-5" });
		expect(line.getAttribute("href")).toBe("/ui/ai/models/-/claude-opus-5-5");
		expect(line.closest("p")?.textContent).toContain("local");
		expect(line.closest("p")?.textContent).toContain("/work/udl");
		expect(line.closest("p")?.textContent).toContain("as user:claude");
	});

	it("draws a tool as one line that opens", async () => {
		const { props } = panel(
			answered({
				events: [
					{ kind: "said", text: "check it" },
					{ kind: "tool_started", name: "Bash", summary: "git status" },
					{ kind: "tool_finished", name: "Bash", ok: true },
					{ kind: "text_delta", text: "Clean." },
				],
			}),
		);

		render(<ChatPanel {...props} />);

		const line = await screen.findByText("Bash");
		expect(line.closest("details")).not.toBeNull();
		expect(screen.getByText("It worked.")).toBeTruthy();
	});

	it("sends with Enter, and a new line with Shift+Enter", async () => {
		const { props, fake } = panel(answered());
		render(<ChatPanel {...props} />);
		const box = await screen.findByLabelText("Message");

		fireEvent.change(box, { target: { value: "hello" } });
		fireEvent.keyDown(box, { key: "Enter", shiftKey: true });
		expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(false);

		fireEvent.keyDown(box, { key: "Enter" });
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(true);
		});
		expect(fake.calls.find((one) => one.name === "orch_chat_send")?.request).toEqual({
			chat: "c-1",
			text: "hello",
			wait: false,
		});
	});

	it("does not send an empty message", async () => {
		const { props, fake } = panel(answered());
		render(<ChatPanel {...props} />);

		fireEvent.click(await screen.findByRole("button", { name: "Send" }));

		expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(false);
	});

	it("says what is said during a turn is queued for the next one", async () => {
		// (The backend queues it: a chat takes one turn at a time, and the person's next words are
		// the next turn — so the composer sends while one runs, rather than refusing.)
		const { props, fake } = panel(answered({ state: "running" }));
		render(<ChatPanel {...props} />);

		const box = await screen.findByLabelText("Message");
		fireEvent.change(box, { target: { value: "and now the tests" } });
		fireEvent.keyDown(box, { key: "Enter" });

		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_send")?.request).toEqual({
				chat: "c-1",
				text: "and now the tests",
				wait: false,
			});
		});
	});

	it("ends the chat only when the person says so", async () => {
		const { props, fake } = panel(answered({ state: "running" }));
		render(<ChatPanel {...props} />);

		fake.yes = false;
		fireEvent.click(await screen.findByRole("button", { name: "End chat" }));

		await waitFor(() => expect(fake.asked.length).toBe(1));
		expect(fake.asked[0]).toContain("End this chat?");
		expect(fake.calls.some((one) => one.name === "orch_chat_stop")).toBe(false);

		fake.yes = true;
		fireEvent.click(screen.getByRole("button", { name: "End chat" }));

		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_stop")).toBe(true);
		});
	});

	it("draws what the harness asked, and allows it for this chat", async () => {
		const { props, fake } = panel(answered({ state: "running", permission: ASKED }));
		render(<ChatPanel {...props} />);

		const card = await screen.findByLabelText("Waiting on you");
		expect(within(card).getByText(/git rebase origin\/main/)).toBeTruthy();

		fireEvent.click(within(card).getByRole("button", { name: "Allow for this chat" }));

		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_permission")?.request).toEqual({
				chat: "c-1",
				request: "p-1",
				decision: "allow_chat",
				message: "",
			});
		});
	});

	it("denies with why", async () => {
		const { props, fake } = panel(answered({ state: "running", permission: ASKED }));
		render(<ChatPanel {...props} />);

		fireEvent.click(await screen.findByRole("button", { name: "Deny" }));
		fireEvent.change(screen.getByLabelText("Why not?"), {
			target: { value: "not that folder" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Deny it" }));

		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_permission")?.request).toEqual({
				chat: "c-1",
				request: "p-1",
				decision: "deny",
				message: "not that folder",
			});
		});
	});

	it("closes the panel, and pops it out", async () => {
		const { props, close, popOut } = panel(answered());
		render(<ChatPanel {...props} />);

		fireEvent.click(await screen.findByRole("button", { name: "Close the chat" }));
		fireEvent.click(screen.getByRole("button", { name: "Pop the chat out" }));

		expect(close).toHaveBeenCalledOnce();
		expect(popOut).toHaveBeenCalledOnce();
	});

	it("asks for a harness and a folder when there is no chat yet", async () => {
		const { props, fake } = panel((name) => {
			if (name === "orch_chat_list") {
				return { items: [] };
			}
			if (name === "orch_list_runners") {
				return RUNNERS;
			}
			if (name === "orch_chat_start") {
				return chat({ state: "running" });
			}
			return { items: [] };
		});
		render(<ChatPanel {...props} />);

		const form = await screen.findByLabelText("A new chat");
		await waitFor(() => {
			expect(within(form).getByLabelText("Harness")).toBeTruthy();
		});
		fireEvent.change(within(form).getByLabelText("Folder"), {
			target: { value: "/work/udl" },
		});
		const start = within(form).getByRole("button", { name: "Start the chat" }) as HTMLButtonElement;
		await waitFor(() => {
			expect(start.disabled).toBe(false);
		});
		fireEvent.click(start);

		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_start")?.request).toEqual({
				runner: "claude-code",
				host: "local",
				directory: "/work/udl",
				model: "",
			});
		});
	});

	it("offers another machine's harnesses when local has none, and starts there (62.19)", async () => {
		const { props, fake } = panel((name, request) => {
			if (name === "orch_chat_list") {
				return { items: [] };
			}
			if (name === "orch_list_runners") {
				if (request.host === "local") {
					return {
						items: [
							{
								host: "local",
								runner: "claude-code",
								health: { installed: false, signed_in: false, version: "" },
								models: [],
							},
						],
						problems: [],
					};
				}
				return {
					items: [
						{
							host: "jeff-wiggle",
							runner: "claude-code",
							health: { installed: true, signed_in: true, version: "2.0.0" },
							models: [{ id: "claude-opus-5-5", name: "Claude Opus 5.5" }],
						},
						{
							host: "jeff-wiggle",
							runner: "codex",
							health: { installed: true, signed_in: true, version: "1.0.0" },
							models: [],
						},
					],
					problems: [],
				};
			}
			if (name === "orch_chat_start") {
				return chat({ state: "running", host: "jeff-wiggle", runner: "codex" });
			}
			return { items: [] };
		});
		render(<ChatPanel {...props} />);

		const form = await screen.findByLabelText("A new chat");
		await waitFor(() => {
			expect(within(form).getByRole("option", { name: "codex on jeff-wiggle" })).toBeTruthy();
		});
		fireEvent.change(within(form).getByLabelText("Harness"), {
			target: { value: "jeff-wiggle/codex" },
		});
		fireEvent.change(within(form).getByLabelText("Folder"), {
			target: { value: "/work/udl" },
		});
		fireEvent.click(within(form).getByRole("button", { name: "Start the chat" }));

		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_start")?.request).toEqual({
				runner: "codex",
				host: "jeff-wiggle",
				directory: "/work/udl",
				model: "",
			});
		});
	});

	it("starts a new chat on the machine and harness of the last chat (62.19)", async () => {
		const { props } = panel((name, request) => {
			if (name === "orch_chat_list") {
				return { items: [chat({ host: "jeff-wiggle", runner: "codex" })] };
			}
			if (name === "orch_list_runners") {
				if (request.host === "local") {
					return { items: [], problems: [] };
				}
				return {
					items: [
						{
							host: "jeff-wiggle",
							runner: "claude-code",
							health: { installed: true, signed_in: true, version: "2.0.0" },
							models: [],
						},
						{
							host: "jeff-wiggle",
							runner: "codex",
							health: { installed: true, signed_in: true, version: "1.0.0" },
							models: [],
						},
					],
					problems: [],
				};
			}
			if (name === "orch_chat_get") {
				return chat({ host: "jeff-wiggle", runner: "codex" });
			}
			return { items: [] };
		});
		render(<ChatPanel {...props} />);

		fireEvent.click(await screen.findByRole("button", { name: "Start a new chat" }));
		const form = await screen.findByLabelText("A new chat");
		await waitFor(() => {
			expect((within(form).getByLabelText("Harness") as HTMLSelectElement).value).toBe(
				"jeff-wiggle/codex",
			);
		});
	});

	it("picks a past chat from the header", async () => {
		const { props, fake } = panel((name) => {
			if (name === "orch_chat_list") {
				return { items: [chat(), chat({ id: "c-2", title: "the second chat" })] };
			}
			if (name === "orch_list_runners") {
				return RUNNERS;
			}
			if (name.startsWith("orch_list_")) {
				return { items: [] };
			}
			return chat({ id: "c-2", title: "the second chat" });
		});
		render(<ChatPanel {...props} />);

		const picker = await screen.findByLabelText("Chats");
		fireEvent.change(picker, { target: { value: "c-2" } });

		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_chat_get").at(-1)?.request).toEqual({
				chat: "c-2",
			});
		});
		await waitFor(() => {
			expect(screen.getByText("the second chat")).toBeTruthy();
		});
	});

	it("completes a task's key after an @", async () => {
		const { props, fake } = panel((name) => {
			if (name === "orch_chat_list") {
				return { items: [chat()] };
			}
			if (name === "orch_list_runners") {
				return RUNNERS;
			}
			// (The operations answer their own collection, as udl does: `tasks`, not `items`.)
			if (name === "orch_list_tasks") {
				return { project: "udl", tasks: [{ key: "29.1" }, { key: "29.10" }] };
			}
			if (name === "orch_list_features") {
				return { project: "udl", features: [{ key: "29" }] };
			}
			if (name === "orch_list_questions") {
				return { project: "udl", questions: [] };
			}
			if (name.startsWith("orch_list_")) {
				return { items: [] };
			}
			return chat();
		});
		render(<ChatPanel {...props} />);

		const box = (await screen.findByLabelText("Message")) as HTMLTextAreaElement;
		fireEvent.change(box, { target: { value: "look at @29.1", selectionStart: 14 } });

		const list = await screen.findByLabelText("Completions");
		fireEvent.click(within(list).getByRole("button", { name: "29.1" }));

		expect(box.value).toBe("look at @29.1 ");
		expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(false);
	});

	it("says the chat is over, and takes no more turns", async () => {
		const { props } = panel(answered({ state: "ended" }));
		render(<ChatPanel {...props} />);

		const box = (await screen.findByLabelText("Message")) as HTMLTextAreaElement;

		expect(box.disabled).toBe(true);
		expect(box.placeholder).toBe("This chat is over.");
	});

	it("says how many things are waiting their turn", async () => {
		const { props } = panel(answered({ pending: 2 }));
		render(<ChatPanel {...props} />);

		expect(await screen.findByText("2 more waiting their turn")).toBeTruthy();
		expect(screen.getByRole("button", { name: "Send (2 waiting)" })).toBeTruthy();
	});

	it("says what a read failed with", async () => {
		const { props } = panel(() => {
			throw new Error("the network is down");
		});
		render(<ChatPanel {...props} />);

		expect(await screen.findByText("the network is down")).toBeTruthy();
	});

	it("keeps what an action said when the chat is read again", async () => {
		const { fake, props } = panel((name, request) => {
			if (name === "orch_chat_send") {
				throw new Error("the harness refused it");
			}
			return answered()(name);
		});
		render(<ChatPanel {...props} />);
		const box = await screen.findByLabelText("Message");
		fireEvent.change(box, { target: { value: "hello" } });
		fireEvent.keyDown(box, { key: "Enter" });
		expect(await screen.findByText("the harness refused it")).toBeTruthy();
		const before = fake.calls.filter((one) => one.name === "orch_chat_get").length;
		fake.emit("orch.chat.event", { chat: "c-1" });
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_chat_get").length).toBeGreaterThan(
				before,
			);
		});
		expect(screen.getByText("the harness refused it")).toBeTruthy();
	});

	it("offers no completions for plain words, and ignores Enter on an empty box", async () => {
		const { props, fake } = panel(answered());
		render(<ChatPanel {...props} />);
		const box = await screen.findByLabelText("Message");

		fireEvent.keyDown(box, { key: "Enter" });
		fireEvent.change(box, { target: { value: "hello there", selectionStart: 11 } });
		expect(screen.queryByLabelText("Completions")).toBeNull();
		expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(false);
	});

	it("completes a slash command and inserts it as its own word", async () => {
		const { props, fake } = panel(answered());
		render(<ChatPanel {...props} />);
		const box = (await screen.findByLabelText("Message")) as HTMLTextAreaElement;

		fireEvent.change(box, { target: { value: "/co", selectionStart: 3 } });
		const list = await screen.findByLabelText("Completions");
		fireEvent.click(within(list).getByRole("button", { name: "/compact" }));
		expect(box.value).toBe("/compact ");
		expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(false);
	});

	it("reads the caret when the selection is unknown, on change and on select", async () => {
		const { props } = panel(answered());
		render(<ChatPanel {...props} />);
		const box = await screen.findByLabelText("Message");
		Object.defineProperty(box, "selectionStart", { configurable: true, get: () => null });

		fireEvent.change(box, { target: { value: "/co" } });
		expect(await screen.findByLabelText("Completions")).toBeTruthy();
		fireEvent.select(box);
		expect(screen.getByLabelText("Completions")).toBeTruthy();
	});
});

describe("the chat's pop-out and return (66.4)", () => {
	it("puts an answer in the comment of the item the chat is about, and remembers where it went", async () => {
		const about = { item: "task:udl:1", note: null, quote: "" };
		const { fake, props } = panel((name) =>
			name === "orch_chat_list" ? { items: [chat({ about })] } : chat({ about }),
		);
		render(<ChatPanel {...props} />);
		const transcript = await screen.findByLabelText("Transcript");
		fireEvent.click(within(transcript).getByRole("button", { name: "Put in my comment" }));
		expect(JSON.parse(localStorage.getItem("udl-comments-draft:task:udl:1") ?? "{}")).toMatchObject(
			{
				text: expect.stringContaining("the queue is fine."),
			},
		);
		expect(fake.toasts.some((one) => one.message.includes("task 1"))).toBe(true);
	});

	it("returns a chat to its comment box and says it is open in the box when the box claimed it", async () => {
		const about = { item: "task:udl:1", note: null, quote: "" };
		localStorage.setItem("udl-chat-place:c-1", "box");
		const { close, props } = panel((name) =>
			name === "orch_chat_list" ? { items: [chat({ about })] } : chat({ about }),
		);
		const { unmount } = render(<ChatPanel {...props} />);
		expect(await screen.findByText("This chat is open in the comment box.")).toBeTruthy();
		expect(screen.queryByLabelText("Transcript")).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Show it here" }));
		expect(localStorage.getItem("udl-chat-place:c-1")).toBe("panel");
		expect(await screen.findByLabelText("Transcript")).toBeTruthy();
		unmount();

		// (A chat not claimed by the box is the panel's, and Return hands it back.)
		localStorage.removeItem("udl-chat-place:c-1");
		const second = panel((name) =>
			name === "orch_chat_list" ? { items: [chat({ about })] } : chat({ about }),
		);
		render(<ChatPanel {...second.props} />);
		const back = await screen.findByRole("button", { name: "Return to comment box" });
		fireEvent.click(back);
		expect(second.close).toHaveBeenCalled();
		expect(localStorage.getItem("udl-chat-place:c-1")).toBe("box");
		expect(localStorage.getItem("udl-comments-chat:task:udl:1")).toBe("c-1");
		expect(close).not.toHaveBeenCalled();
	});

	it("hides the pop-out button when there is no chat, and pops out when there is one", async () => {
		const { props } = panel((name) => (name === "orch_chat_list" ? { items: [] } : { items: [] }));
		const first = render(<ChatPanel {...props} />);
		await waitFor(() => {
			expect(screen.queryByRole("button", { name: "Pop the chat out" })).toBeNull();
		});
		first.unmount();

		const about = { item: "task:udl:1", note: null, quote: "" };
		const second = panel((name) =>
			name === "orch_chat_list" ? { items: [chat({ about })] } : chat({ about }),
		);
		render(<ChatPanel {...second.props} />);
		await screen.findByLabelText("Transcript");
		await waitFor(() => {
			expect(localStorage.getItem("udl-chat-place:c-1")).toBe("panel");
		});
		fireEvent.click(screen.getByRole("button", { name: "Pop the chat out" }));
		expect(second.popOut).toHaveBeenCalledOnce();
		// (The window claims its place once it is open; a blocked pop-up leaves it in the panel.)
		expect(localStorage.getItem("udl-chat-place:c-1")).toBe("panel");
	});

	it("writes its place once while ten stream events arrive", async () => {
		const set = vi.spyOn(Storage.prototype, "setItem");
		const { fake, props } = panel(answered());
		render(<ChatPanel {...props} />);
		await screen.findByLabelText("Transcript");
		await waitFor(() => {
			expect(localStorage.getItem("udl-chat-place:c-1")).toBe("panel");
		});
		const writes = (): number =>
			set.mock.calls.filter(([key]) => key === "udl-chat-place:c-1").length;
		const before = writes();
		for (let i = 0; i < 10; i += 1) {
			fake.emit("orch.chat.event", { chat: "c-1" });
		}
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_chat_get").length).toBeGreaterThan(1);
		});
		expect(writes()).toBe(before);
		set.mockRestore();
	});
});

describe("a chat's item and attaching it (66.4)", () => {
	it("shows what the chat is about in the header, with a link to it", async () => {
		const about = { item: "task:udl:26.1", note: null, quote: "" };
		const { props } = panel((name) =>
			name === "orch_chat_list" ? { items: [chat({ about })] } : chat({ about }),
		);
		render(<ChatPanel {...props} />);
		const link = await screen.findByRole("link", { name: "26.1" });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/26.1");
		expect(screen.getByText("About")).toBeTruthy();
	});

	it("attaches the chat on show to the item whose page is open", async () => {
		setCurrentAbout("task:udl:26.1");
		let attached = false;
		const { fake, props } = panel((name) => {
			const about = attached ? { item: "task:udl:26.1", note: null, quote: "" } : null;
			if (name === "orch_chat_list") return { items: [chat({ about })] };
			if (name === "orch_chat_about") {
				attached = true;
				return chat({ about });
			}
			return chat({ about });
		});
		render(<ChatPanel {...props} />);
		const button = await screen.findByRole("button", { name: "Talk about this task" });
		fireEvent.click(button);
		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_about")?.request).toEqual({
				chat: "c-1",
				item: "task:udl:26.1",
			});
		});
		await waitFor(() => {
			expect(fake.toasts.some((one) => one.message.includes("task 26.1"))).toBe(true);
		});
	});
});

describe("a chat's window and deleted item (66.4)", () => {
	it("gives the chat back to the box when its window closes", async () => {
		window.history.pushState({}, "", "/ui/panel/orch/chat");
		setPlace("c-1", "window");
		const { props } = panel(answered());
		render(<ChatPanel {...props} />);
		await screen.findByLabelText("Transcript");
		fireEvent(window, new Event("pagehide"));
		expect(localStorage.getItem("udl-chat-place:c-1")).toBeNull();
		window.history.pushState({}, "", "/");
	});

	it("says why when attaching to an item deleted meanwhile fails", async () => {
		setCurrentAbout("task:udl:26.1");
		const { fake, props } = panel((name) => {
			if (name === "orch_chat_about") throw new Error("does_not_exist: Task gone");
			if (name === "orch_chat_list") return { items: [chat()] };
			return chat();
		});
		render(<ChatPanel {...props} />);
		const button = await screen.findByRole("button", { name: "Talk about this task" });
		fireEvent.click(button);
		await waitFor(() => {
			expect(fake.toasts.some((one) => one.kind === "error")).toBe(true);
		});
		expect(fake.toasts.some((one) => one.kind === "success")).toBe(false);
	});
});

describe("chat window controls (66.4)", () => {
	it("claims the place when opened as its own window", async () => {
		window.history.pushState({}, "", "/ui/panel/orch/chat");
		localStorage.removeItem("udl-chat-place:c-1");
		const { props } = panel(answered());
		render(<ChatPanel {...props} />);
		await screen.findByLabelText("Transcript");
		await waitFor(() => {
			expect(localStorage.getItem("udl-chat-place:c-1")).toBe("window");
		});
		window.history.pushState({}, "", "/");
	});

	it("calls popOut without moving a chat that is already in its window", async () => {
		window.history.pushState({}, "", "/ui/panel/orch/chat");
		setPlace("c-1", "window");
		const { props } = panel(answered());
		render(<ChatPanel {...props} />);
		fireEvent.click(await screen.findByRole("button", { name: "Pop the chat out" }));
		expect(localStorage.getItem("udl-chat-place:c-1")).toBe("window");
		window.history.pushState({}, "", "/");
	});

	it("starts a new chat from the plus button", async () => {
		localStorage.setItem("udl.orch.chat", "c-1");
		const { props } = panel(answered());
		render(<ChatPanel {...props} />);
		fireEvent.click(await screen.findByRole("button", { name: "Start a new chat" }));
		await waitFor(() => {
			expect(localStorage.getItem("udl.orch.chat")).toBeNull();
		});
	});
});
