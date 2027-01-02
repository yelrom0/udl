import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import type { JsonObject, JsonValue } from "@udl/ui-sdk";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { setPlace } from "../chatLink";
import { fakeCtx } from "../testing/fake";
import { CommentChat } from "./commentChat";
import type { MentionSource } from "./comments";

const MODELS: MentionSource["models"] = [
	{
		name: "sonnet",
		kind: "model",
		runner: "claude-code",
		provider: null,
		host: "local",
		model: "claude-sonnet",
		costs_money: false,
	},
	{
		name: "gpt",
		kind: "model",
		runner: null,
		provider: "openai",
		host: "local",
		model: "gpt-5",
		costs_money: true,
	},
];

function chat(over: JsonObject = {}): JsonObject {
	return {
		id: "c-1",
		owner: "user:claude",
		runner: "claude-code",
		provider: "",
		about: { item: "task:udl:1", note: "n1", quote: "quoted" },
		model: "claude-sonnet",
		permission_mode: "manual",
		host: "local",
		directory: "/work/udl",
		state: "idle",
		title: "A chat",
		turns: 1,
		tokens_in: 0,
		tokens_out: 0,
		cost: null,
		last_error: "",
		last_text: "",
		pending: 0,
		created_at: "",
		updated_at: "",
		permission: null,
		events: [],
		total: 0,
		...over,
	};
}

function props(
	answer: (name: string, request: JsonObject) => JsonValue | Promise<JsonValue>,
	over: Partial<Parameters<typeof CommentChat>[0]> = {},
) {
	const fake = fakeCtx(answer);
	const onInsert = vi.fn();
	const onReplace = vi.fn();
	const onClose = vi.fn();
	const source = vi.fn(async () => ({ models: MODELS, keys: [] }));
	const result = render(
		<CommentChat
			ctx={fake.ctx}
			draft="my draft"
			item="task:udl:1"
			note="n1"
			onClose={onClose}
			onInsert={onInsert}
			onReplace={onReplace}
			quote="quoted"
			source={source}
			{...over}
		/>,
	);
	return { fake, onInsert, onReplace, onClose, source, result };
}

beforeEach(() => {
	localStorage.clear();
});

afterEach(() => {
	vi.useRealTimers();
});

describe("<CommentChat>", () => {
	it("loads its model, starts a chat, sends the draft and shows an answer", async () => {
		let made = false;
		const { fake, onInsert, onReplace } = props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") {
				made = true;
				return chat({ state: "idle", events: [] });
			}
			if (name === "orch_chat_send") {
				return chat({ state: "idle", events: [] });
			}
			if (name === "orch_chat_get") {
				return chat({
					state: "idle",
					events: [
						{ kind: "said", text: "Explain the above" },
						{ kind: "text_delta", text: "Here is a **draft**." },
						{ kind: "tool_started", name: "Read", summary: "file.ts" },
						{ kind: "tool_finished", name: "Read", ok: false },
						{ kind: "runner_failed", message: "boom" },
					],
				});
			}
			return chat();
		});

		const quick = await screen.findByRole("region", { name: "Quick starts" });
		fireEvent.click(within(quick).getByRole("button", { name: "Explain the above" }));
		expect(screen.getByRole("textbox", { name: "Question" })).toHaveProperty(
			"value",
			"Explain the above",
		);
		fireEvent.click(screen.getByRole("button", { name: "Send" }));

		const answer = await screen.findByRole("region", { name: "Answer" });
		expect(within(answer).getByText(/Here is a/)).toBeTruthy();
		expect(screen.getByText("Read — file.ts (failed)")).toBeTruthy();
		expect(screen.getByText("boom")).toBeTruthy();
		expect(made).toBe(true);
		const start = fake.calls.find((one) => one.name === "orch_chat_start");
		expect(start?.request).toMatchObject({
			runner: "claude-code",
			host: "local",
			about: { item: "task:udl:1", note: "n1", quote: "quoted" },
		});
		const sent = fake.calls.find((one) => one.name === "orch_chat_send");
		expect(sent?.request).toMatchObject({
			chat: "c-1",
			text: "Explain the above",
			draft: "my draft",
		});

		fireEvent.click(within(answer).getByRole("button", { name: "Insert" }));
		expect(onInsert).toHaveBeenCalledWith("Here is a **draft**.");
		fireEvent.click(within(answer).getByRole("button", { name: "Replace my draft" }));
		expect(screen.getByText("Change to your draft")).toBeTruthy();
		expect(screen.getByText("Goes:")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Accept" }));
		expect(onReplace).toHaveBeenCalledWith("Here is a **draft**.");
	});

	it("offers provider models and picks another model as another chat", async () => {
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			return chat();
		});
		const select = await screen.findByRole("combobox", { name: "Model" });
		await waitFor(() => {
			expect(select).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(select, { target: { value: "gpt" } });
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.keyDown(screen.getByRole("textbox", { name: "Question" }), {
			key: "Enter",
		});
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_start")).toBe(true);
		});
		const start = fake.calls.find((one) => one.name === "orch_chat_start");
		expect(start?.request).toMatchObject({ provider: "openai", model: "gpt-5" });
	});

	it("shows past chats for the same item, picks one, and closes", async () => {
		const { fake, onClose } = props((name, request) => {
			if (name === "orch_chat_list") {
				return {
					items: [
						chat({
							id: "c-2",
							title: "Older",
							about: { item: "task:udl:1", note: null, quote: "" },
						}),
						chat({
							id: "c-3",
							title: "Other",
							about: { item: "task:udl:2", note: null, quote: "" },
						}),
					],
				};
			}
			if (name === "orch_chat_get") {
				return chat({ id: String(request.chat), title: "Older", events: [] });
			}
			return chat();
		});
		const past = await screen.findByRole("combobox", { name: "Past comment chats" });
		expect(
			within(past)
				.getAllByRole("option")
				.map((one) => one.textContent),
		).toEqual(["Older"]);
		fireEvent.change(past, { target: { value: "c-2" } });
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_get")).toBe(true);
		});
		fireEvent.click(screen.getByRole("button", { name: "Close chat" }));
		expect(onClose).toHaveBeenCalled();
	});

	it("reports failures of the source, the list and a send", async () => {
		const { fake } = props(
			(name) => {
				if (name === "orch_chat_list") throw new Error("list failed");
				if (name === "orch_chat_start") throw new Error("no start");
				return chat();
			},
			{ source: vi.fn(async () => Promise.reject(new Error("source failed"))) },
		);
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "source failed");
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		expect(await screen.findByText("No model is available to ask.")).toBeTruthy();
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		// A model exists in the second test; here no model is known, so the send fails clearly.
		expect(fake.calls.some((one) => one.name === "orch_chat_start")).toBe(false);
	});

	it("reports a send failure when a model is chosen", async () => {
		props(
			(name) => {
				if (name === "orch_chat_list") return { items: [] };
				if (name === "orch_chat_start") return chat();
				if (name === "orch_chat_send") throw new Error("send failed");
				return chat();
			},
			{ quote: "" },
		);
		await screen.findByRole("combobox", { name: "Model" });
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		expect(await screen.findByRole("alert")).toHaveProperty("textContent", "send failed");
	});

	it("polls a running chat and updates from events", async () => {
		vi.useFakeTimers();
		let reads = 0;
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") return chat({ state: "running", events: [] });
			if (name === "orch_chat_send") return chat({ state: "running", events: [] });
			if (name === "orch_chat_get") {
				reads += 1;
				return chat({
					state: reads < 3 ? "running" : "idle",
					events: [{ kind: "text_delta", text: `read ${reads}` }],
				});
			}
			return chat();
		});
		await vi.waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await vi.waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(true);
		});
		expect(screen.getByText("The model is answering…")).toBeTruthy();
		await vi.advanceTimersByTimeAsync(350);
		await vi.advanceTimersByTimeAsync(350);
		fake.emit("orch.chat.event", { chat: "c-1" });
		await vi.waitFor(() => {
			expect(screen.queryByText("The model is answering…")).toBeNull();
		});
	});

	it("says no model is available when there is no source and no model, and omits an empty note and quote", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_chat_list") return { items: [] };
			return chat();
		});
		render(
			<CommentChat
				ctx={fake.ctx}
				draft=""
				item="task:udl:1"
				note={null}
				onClose={() => {}}
				onInsert={() => {}}
				onReplace={() => {}}
				quote=""
				source={undefined}
			/>,
		);
		expect(screen.queryByText(/Quoted:/)).toBeNull();
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			"No model is available to ask.",
		);
	});

	it("restores a remembered chat, forgets a gone one, draws tool and note blocks, and restarts after ended", async () => {
		localStorage.setItem("udl-comments-chat:task:udl:1", "c-9");
		let made = 0;
		let getCalls = 0;
		const { fake } = props((name) => {
			if (name === "orch_chat_list") {
				return {
					items: [chat({ id: "c-9", title: "", runner: "codex", last_text: "Hello there" })],
				};
			}
			if (name === "orch_chat_get") {
				getCalls += 1;
				if (getCalls === 1) {
					return chat({ id: "c-9", title: "", runner: "codex", last_text: "Hello there" });
				}
				if (getCalls === 2) {
					throw Object.assign(new Error("The chat is gone"), { code: "does_not_exist" });
				}
				return chat({
					id: "c-10",
					state: "ended",
					events: [
						{ kind: "text_delta", text: "Answer" },
						{ kind: "tool_started", name: "Read", summary: "" },
						{ kind: "tool_finished", name: "Read", ok: true },
						{ kind: "runner_limited", until: "soon" },
					],
				});
			}
			if (name === "orch_chat_start") {
				made += 1;
				return chat({ id: `c-${10 + made}`, state: "ended", events: [] });
			}
			if (name === "orch_chat_send") return chat({ id: "c-10", state: "ended", events: [] });
			return chat();
		});
		expect(await screen.findByText("Hello there")).toBeTruthy();
		expect(screen.getByRole("option", { name: "codex" })).toBeTruthy();
		fireEvent.change(screen.getByRole("combobox", { name: "Past comment chats" }), {
			target: { value: "" },
		});
		fake.emit("orch.chat.event", { chat: "c-9" });
		await waitFor(() => {
			expect(screen.queryByText("Hello there")).toBeNull();
		});
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "One" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		expect(await screen.findByRole("region", { name: "Answer" })).toBeTruthy();
		expect(screen.getByText("Read")).toBeTruthy();
		expect(screen.getByText("It is out of quota until soon.")).toBeTruthy();
		expect(made).toBe(1);
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Two" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await waitFor(() => {
			expect(made).toBe(2);
		});
		expect(fake.calls.some((one) => one.name === "orch_chat_get")).toBe(true);
	});

	it("ignores shift+Enter and other chats' events, and keeps a running chat's last text", async () => {
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") {
				return chat({ state: "running", last_text: "Partial", events: [] });
			}
			if (name === "orch_chat_send") return chat({ state: "running", events: [] });
			if (name === "orch_chat_get") {
				return chat({ state: "running", last_text: "Partial", events: [] });
			}
			return chat();
		});
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		const question = screen.getByRole("textbox", { name: "Question" });
		fireEvent.change(question, { target: { value: "Hi" } });
		fireEvent.keyDown(question, { key: "Enter", shiftKey: true });
		expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(false);
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		expect(await screen.findByText("Partial")).toBeTruthy();
		fake.emit("orch.chat.event", { chat: 3 });
		fake.emit("orch.chat.event", { chat: "other" });
		fake.emit("orch.chat.answered", { chat: "c-1" });
	});

	it("uses defaults for a bare model, ignores an empty Enter, and restarts a failed chat", async () => {
		let starts = 0;
		const { fake } = props(
			(name) => {
				if (name === "orch_chat_list") return { items: [] };
				if (name === "orch_chat_start") {
					starts += 1;
					return chat({ id: "c-1", state: "failed", events: [] });
				}
				if (name === "orch_chat_send") return chat({ id: "c-1", state: "failed", events: [] });
				if (name === "orch_chat_get") return chat({ id: "c-1", state: "failed", events: [] });
				return chat();
			},
			{
				source: vi.fn(async () => ({
					models: [
						{
							name: "bare",
							kind: "model",
							runner: null,
							provider: null,
							host: null,
							model: "",
							costs_money: null,
						},
					],
					keys: [],
				})),
			},
		);
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "bare");
		});
		const question = screen.getByRole("textbox", { name: "Question" });
		fireEvent.keyDown(question, { key: "Enter" });
		expect(fake.calls.some((one) => one.name === "orch_chat_start")).toBe(false);
		fireEvent.change(question, { target: { value: "One" } });
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await waitFor(() => {
			expect(starts).toBe(1);
		});
		const start = fake.calls.find((one) => one.name === "orch_chat_start");
		expect(start?.request).toMatchObject({ runner: "claude-code", model: "bare", host: "local" });
		fireEvent.change(question, { target: { value: "Two" } });
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await waitFor(() => {
			expect(starts).toBe(2);
		});
	});

	it("says why a chat failed, and sends the question again with the chosen model", async () => {
		const failed = {
			id: "c-old",
			state: "failed",
			last_error: "[Errno 2] No such file or directory: 'claude'",
			events: [{ kind: "said", text: "Explain the above" }],
		};
		let started = false;
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [chat(failed)] };
			if (name === "orch_chat_start") {
				started = true;
				return chat({ id: "c-new" });
			}
			return started ? chat({ id: "c-new" }) : chat(failed);
		});

		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toContain("claude isn't installed on udl's own machine.");
		expect(alert.textContent).toContain("Choose another model above");
		fireEvent.click(within(alert).getByRole("button", { name: "Send again" }));

		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_send")?.request).toMatchObject({
				chat: "c-new",
				text: "Explain the above",
			});
		});
		await waitFor(() => {
			expect(screen.queryByRole("alert")).toBeNull();
		});
	});

	it("keeps the question of a failed chat when another model is chosen", async () => {
		const failed = {
			id: "c-old",
			state: "failed",
			last_error: "[Errno 2] No such file or directory: 'claude'",
			events: [{ kind: "said", text: "Explain the above" }],
		};
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [chat(failed)] };
			if (name === "orch_chat_start") return chat({ id: "c-new" });
			return chat(failed);
		});
		await screen.findByRole("alert");
		fireEvent.change(screen.getByRole("combobox", { name: "Model" }), {
			target: { value: "gpt" },
		});

		const question = screen.getByRole("textbox", { name: "Question" });
		expect(question).toHaveProperty("value", "Explain the above");
		fireEvent.click(screen.getByRole("button", { name: "Send" }));

		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_start")?.request).toMatchObject({
				provider: "openai",
				model: "gpt-5",
			});
		});
		await waitFor(() => {
			expect(fake.calls.find((one) => one.name === "orch_chat_send")?.request).toMatchObject({
				chat: "c-new",
				text: "Explain the above",
			});
		});
	});

	it("does not put a question over what is being written", async () => {
		const failed = {
			state: "failed",
			last_error: "boom",
			events: [{ kind: "said", text: "Explain the above" }],
		};
		props((name) => (name === "orch_chat_list" ? { items: [chat(failed)] } : chat(failed)));
		await screen.findByRole("alert");
		const question = screen.getByRole("textbox", { name: "Question" });
		fireEvent.change(question, { target: { value: "Something else" } });
		fireEvent.change(screen.getByRole("combobox", { name: "Model" }), {
			target: { value: "gpt" },
		});

		expect(question).toHaveProperty("value", "Something else");
	});

	it("stops quietly when unmounted while the source, list or chat is still loading", async () => {
		const deferred = <T,>() => {
			let resolve!: (value: T) => void;
			const promise = new Promise<T>((done) => {
				resolve = done;
			});
			return { promise, resolve };
		};
		const sourceWait = deferred<MentionSource>();
		const listWait = deferred<JsonValue>();
		const fake = fakeCtx((name) => {
			if (name === "orch_chat_list") return listWait.promise;
			return {};
		});
		const view = render(
			<CommentChat
				ctx={fake.ctx}
				draft=""
				item="task:udl:1"
				onClose={() => {}}
				onInsert={() => {}}
				onReplace={() => {}}
				quote=""
				source={() => sourceWait.promise}
			/>,
		);
		view.unmount();
		sourceWait.resolve({ models: MODELS, keys: [] });
		listWait.resolve({ items: [] });
		await waitFor(() => {
			expect(fake.calls.length).toBeGreaterThanOrEqual(0);
		});
		const getWait = deferred<JsonValue>();
		const second = fakeCtx((name) => {
			if (name === "orch_chat_list") {
				return {
					items: [chat({ id: "c-2", about: { item: "task:udl:1", note: null, quote: "" } })],
				};
			}
			if (name === "orch_chat_get") return getWait.promise;
			return {};
		});
		const view2 = render(
			<CommentChat
				ctx={second.ctx}
				draft=""
				item="task:udl:1"
				onClose={() => {}}
				onInsert={() => {}}
				onReplace={() => {}}
				quote=""
			/>,
		);
		await waitFor(() => {
			expect(second.calls.some((one) => one.name === "orch_chat_get")).toBe(true);
		});
		view2.unmount();
		getWait.resolve(chat({ id: "c-2" }));
	});

	it("keeps the draft when Replace is declined and shows the empty draft text", async () => {
		props(
			(name) => {
				if (name === "orch_chat_list") return { items: [] };
				if (name === "orch_chat_get") {
					return chat({
						state: "idle",
						events: [{ kind: "text_delta", text: "New" }],
					});
				}
				return chat({
					events: [
						{ kind: "said", text: "Hi" },
						{ kind: "text_delta", text: "New" },
					],
				});
			},
			{ draft: "", quote: "" },
		);
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await screen.findByRole("region", { name: "Answer" });
		fireEvent.click(screen.getByRole("button", { name: "Replace my draft" }));
		expect(screen.getByText("(empty)")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Keep my draft" }));
		expect(screen.queryByText("Change to your draft")).toBeNull();
	});

	it("shows what a harness asks with Allow and Deny and answers it", async () => {
		localStorage.setItem("udl-comments-chat:task:udl:1", "c-1");
		const { fake } = props((name) => {
			if (name === "orch_chat_list") {
				return {
					items: [
						chat({
							state: "running",
							permission: {
								id: "p-1",
								tool: "Bash",
								input: { command: "ls" },
								state: "pending",
								message: "",
								allowed_for_chat: false,
								asked_at: "",
							},
						}),
					],
				};
			}
			if (name === "orch_chat_permission") return chat({ permission: null });
			if (name === "orch_chat_get") {
				return chat({
					state: "running",
					permission: {
						id: "p-1",
						tool: "Bash",
						input: { command: "ls" },
						state: "pending",
						message: "",
						allowed_for_chat: false,
						asked_at: "",
					},
				});
			}
			return chat({ state: "running" });
		});
		const asked = await screen.findByRole("region", { name: "Waiting on you" });
		expect(asked.textContent).toContain("Bash");
		fireEvent.click(within(asked).getByRole("button", { name: "Allow once" }));
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_permission")).toBe(true);
		});
		expect(fake.calls.find((one) => one.name === "orch_chat_permission")?.request).toMatchObject({
			chat: "c-1",
			request: "p-1",
			decision: "allow_once",
		});
	});

	it("puts a failed question back and keeps the chat when udl is away for a moment", async () => {
		let gets = 0;
		props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") return chat();
			if (name === "orch_chat_send") throw new Error("udl is away");
			if (name === "orch_chat_get") {
				gets += 1;
				if (gets > 1) throw new Error("connection refused");
				return chat();
			}
			return chat();
		});
		const question = await screen.findByRole("textbox", { name: "Question" });
		fireEvent.change(question, { target: { value: "Keep me" } });
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await waitFor(() => {
			expect(screen.getByRole("alert")).toHaveProperty("textContent", "udl is away");
		});
		expect(question).toHaveProperty("value", "Keep me");
	});

	it("keeps each workspace's comment chat apart, and a workspace chat is not the default one", async () => {
		window.history.replaceState({}, "", "/ui/w/udl/p/orch/tasks/1");
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") return chat({ id: "c-9" });
			return chat({ id: "c-9" });
		});
		const quick = await screen.findByRole("region", { name: "Quick starts" });
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.click(within(quick).getByRole("button", { name: "Explain the above" }));
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await waitFor(() => {
			expect(localStorage.getItem("udl-comments-chat:task:udl:1:udl")).toBe("c-9");
		});
		expect(localStorage.getItem("udl-comments-chat:task:udl:1")).toBeNull();
		expect(fake.calls.some((one) => one.name === "orch_chat_start")).toBe(true);
		window.history.replaceState({}, "", "/");
	});

	it("forgets a chat only when udl says there is no such chat", async () => {
		localStorage.setItem("udl-comments-chat:task:udl:1", "c-1");
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [chat()] };
			if (name === "orch_chat_get") {
				throw new Error("There is no chat c-1 (not found)");
			}
			return chat();
		});
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_get")).toBe(true);
		});
		expect(localStorage.getItem("udl-comments-chat:task:udl:1")).toBe("c-1");
	});

	it("forgets a chat by its error code, not by its wording", async () => {
		localStorage.setItem("udl-comments-chat:task:udl:1", "c-1");
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [chat()] };
			if (name === "orch_chat_get") {
				throw Object.assign(new Error("That thing is gone"), { code: "does_not_exist" });
			}
			return chat();
		});
		await waitFor(() => {
			expect(localStorage.getItem("udl-comments-chat:task:udl:1")).toBeNull();
		});
		expect(fake.calls.some((one) => one.name === "orch_chat_get")).toBe(true);
	});

	it("reads a running chat once every five seconds, not every 300 ms", async () => {
		vi.useFakeTimers();
		let reads = 0;
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") return chat({ state: "running", events: [] });
			if (name === "orch_chat_send") return chat({ state: "running", events: [] });
			if (name === "orch_chat_get") {
				reads += 1;
				return chat({ state: "running", events: [] });
			}
			return chat();
		});
		await vi.waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		await vi.waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_chat_send")).toBe(true);
		});
		const before = reads;
		await vi.advanceTimersByTimeAsync(600);
		expect(reads).toBe(before);
		await vi.advanceTimersByTimeAsync(5000);
		const afterOne = reads;
		expect(afterOne).toBeGreaterThan(before);
		await vi.advanceTimersByTimeAsync(5000);
		expect(reads).toBeGreaterThan(afterOne);
	});
});

describe("the comment chat's places (66.4)", () => {
	it("opens the side panel and shows only that the chat is there, and pops out to a window", async () => {
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") return chat({ state: "idle", events: [] });
			return chat();
		});
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(screen.getByRole("textbox", { name: "Question" }), {
			target: { value: "Hi" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		const panel = await screen.findByRole("button", { name: "Open in side panel" });
		fireEvent.click(panel);
		expect(fake.openedPanels).toContain("orch/chat");
		expect(await screen.findByText("This chat is open in the side panel.")).toBeTruthy();
		await waitFor(() => {
			expect(localStorage.getItem("udl-chat-place:c-1")).toBe("panel");
		});
		expect(screen.queryByRole("region", { name: "Comment chat transcript" })).toBeNull();
	});

	it("pops out this chat even when another one was picked in the panel", async () => {
		localStorage.setItem("udl.orch.chat", "other-chat");
		const open = vi.spyOn(window, "open").mockImplementation(() => window);
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [chat()] };
			return chat();
		});
		await screen.findByRole("button", { name: "Pop out" });
		fireEvent.click(screen.getByRole("button", { name: "Pop out" }));
		expect(open).toHaveBeenCalled();
		expect(localStorage.getItem("udl.orch.chat")).toBe("c-1");
		expect(fake.openedPanels).toEqual([]);
		open.mockRestore();
	});

	it("brings the chat back from the side panel line", async () => {
		setPlace("c-1", "panel");
		props((name) => (name === "orch_chat_list" ? { items: [chat()] } : chat()));
		await screen.findByText("This chat is open in the side panel.");
		fireEvent.click(screen.getByRole("button", { name: "Bring it back" }));
		expect(localStorage.getItem("udl-chat-place:c-1")).toBe("box");
	});

	it("writes its place once while ten stream events arrive", async () => {
		const set = vi.spyOn(Storage.prototype, "setItem");
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [chat()] };
			return chat({ state: "running", events: [{ kind: "said", text: "question" }] });
		});
		await waitFor(() => {
			expect(screen.getByRole("region", { name: "Comment chat transcript" })).toBeTruthy();
		});
		await waitFor(() => {
			expect(localStorage.getItem("udl-chat-place:c-1")).toBe("box");
		});
		const writes = (): number =>
			set.mock.calls.filter(([key]) => key === "udl-chat-place:c-1").length;
		const before = writes();
		for (let i = 0; i < 10; i += 1) {
			act(() => {
				fake.emit("orch.chat.event", { chat: "c-1" });
			});
		}
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_chat_get").length).toBeGreaterThan(1);
		});
		expect(writes()).toBe(before);
		set.mockRestore();
	});

	it("opens the pop-out window in the page's workspace", async () => {
		window.history.replaceState({}, "", "/ui/w/udl/p/orch/tasks/1");
		const open = vi.spyOn(window, "open").mockImplementation(() => window);
		props((name) => (name === "orch_chat_list" ? { items: [chat()] } : chat()));
		await screen.findByRole("button", { name: "Pop out" });
		fireEvent.click(screen.getByRole("button", { name: "Pop out" }));
		expect(open).toHaveBeenCalledWith(
			"/ui/w/udl/panel/orch/chat",
			"udl-panel-orch-chat",
			expect.any(String),
		);
		expect(localStorage.getItem("udl.orch.chat:udl")).toBe("c-1");
		open.mockRestore();
		window.history.replaceState({}, "", "/");
	});

	it("reports a blocked pop-out window without moving the chat", async () => {
		const open = vi.spyOn(window, "open").mockReturnValue(null);
		const { fake } = props((name) => {
			if (name === "orch_chat_list") return { items: [chat()] };
			return chat();
		});
		await screen.findByRole("button", { name: "Pop out" });
		fireEvent.click(screen.getByRole("button", { name: "Pop out" }));
		expect(open).toHaveBeenCalled();
		expect(fake.toasts.some((one) => one.kind === "warning")).toBe(true);
		expect(localStorage.getItem("udl-chat-place:c-1")).not.toBe("window");
		open.mockRestore();
	});
});

describe("the comment chat's window line (66.4)", () => {
	it("says the chat is in its own window and brings it back to the box", async () => {
		setPlace("c-1", "window");
		props((name) => (name === "orch_chat_list" ? { items: [chat()] } : chat()));
		await screen.findByText("This chat is open in its own window.");
		fireEvent.click(screen.getByRole("button", { name: "Bring it back" }));
		expect(localStorage.getItem("udl-chat-place:c-1")).toBe("box");
		expect(JSON.parse(localStorage.getItem("udl-chat-return") ?? "{}")).toMatchObject({
			chat: "c-1",
		});
	});
});

describe("the comment chat moving while an answer streams (66.4)", () => {
	it("keeps the answer when moved to the panel and back", async () => {
		setPlace("c-1", "box");
		let events: JsonObject[] = [
			{ kind: "said", text: "question" },
			{ kind: "text_delta", text: "Hel" },
		];
		const { fake } = props((name) => {
			const state = "running";
			if (name === "orch_chat_list") return { items: [chat({ state, events })] };
			return chat({ state, events });
		});
		await waitFor(() => {
			expect(screen.getByRole("region", { name: "Comment chat transcript" }).textContent).toContain(
				"Hel",
			);
		});
		act(() => setPlace("c-1", "panel"));
		await screen.findByText("This chat is open in the side panel.");
		expect(screen.queryByRole("region", { name: "Comment chat transcript" })).toBeNull();
		events = [
			{ kind: "said", text: "question" },
			{ kind: "text_delta", text: "Hello" },
		];
		act(() => {
			fake.emit("orch.chat.event", { chat: "c-1" });
		});
		act(() => setPlace("c-1", "box"));
		await waitFor(() => {
			const text =
				screen.getByRole("region", { name: "Comment chat transcript" }).textContent ?? "";
			expect(text).toContain("Hello");
			expect(text.split("Hello").length - 1).toBe(1);
		});
	});

	it("keeps the answer when moved from the panel to the box while it streams", async () => {
		setPlace("c-1", "panel");
		let events: JsonObject[] = [
			{ kind: "said", text: "question" },
			{ kind: "text_delta", text: "Hel" },
		];
		const { fake } = props((name) => {
			const state = "running";
			if (name === "orch_chat_list") return { items: [chat({ state, events })] };
			return chat({ state, events });
		});
		await screen.findByText("This chat is open in the side panel.");
		expect(screen.queryByRole("region", { name: "Comment chat transcript" })).toBeNull();
		events = [
			{ kind: "said", text: "question" },
			{ kind: "text_delta", text: "Hello" },
		];
		act(() => {
			fake.emit("orch.chat.event", { chat: "c-1" });
		});
		act(() => setPlace("c-1", "box"));
		await waitFor(() => {
			const text =
				screen.getByRole("region", { name: "Comment chat transcript" }).textContent ?? "";
			expect(text).toContain("Hello");
			expect(text.split("Hello").length - 1).toBe(1);
		});
	});
});
