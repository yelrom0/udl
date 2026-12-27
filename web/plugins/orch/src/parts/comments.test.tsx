import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { draftKey, putInComment } from "../chatLink";
import type { Mentionable, MentionRun, Note } from "../model";
import { fakeCtx } from "../testing/fake";
import { Comments, type MentionSource, mentionablesOf } from "./comments";

afterEach(() => {
	localStorage.clear();
});

function chatAnswer() {
	return (name: string, request: Record<string, unknown>) => {
		if (name === "orch_list_mentionable") {
			return {
				models: [
					{
						name: "sonnet",
						runner: "claude-code",
						provider: null,
						host: "local",
						model: "claude-sonnet",
						costs_money: false,
					},
				],
				keys: [],
			};
		}
		if (name === "orch_get_task") return { task: { spec: "selected text" } };
		if (name === "orch_chat_list") return { items: [] };
		if (name === "orch_chat_start") return { id: "c-1", state: "idle", events: [] };
		if (name === "orch_chat_send") return { id: "c-1", state: "idle", events: [] };
		if (name === "orch_chat_get") {
			return {
				id: "c-1",
				state: "idle",
				events: [
					{ kind: "said", text: String(request.text ?? "q") },
					{ kind: "text_delta", text: "Use @sonnet here" },
				],
			};
		}
		return {};
	};
}

const NOTES = [
	{
		id: "n1",
		at: "2026-11-24T01:00:00Z",
		author: "claude",
		note_kind: "review",
		text: "Reviewed.",
	},
	{
		id: "n2",
		at: "2026-11-24T02:00:00Z",
		author: "deepseek-a",
		note_kind: "progress",
		text: "A reply.",
		reply_to: "n1",
	},
];

const MODEL: Mentionable = {
	name: "sonnet",
	kind: "model",
	runner: "claude-code",
	provider: null,
	host: "local",
	model: "claude-sonnet",
	costs_money: false,
};

function sourceOf(
	models: readonly Mentionable[] = [MODEL],
	keys = ["26.1", "F-1"],
): () => Promise<MentionSource> {
	return vi.fn(async () => ({ models, keys }));
}

describe("<Comments>", () => {
	it("draws threads one level deep and keeps old notes readable", () => {
		render(<Comments notes={NOTES} />);
		const list = screen.getByRole("list", { name: "Comments" });
		expect(list.textContent).toContain("Reviewed.");
		expect(list.textContent).toContain("A reply.");
		const replies = screen.getByRole("list", { name: "Replies" });
		expect(replies.textContent).toContain("A reply.");
	});

	it("sends a reply", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={NOTES} onAdd={add} />);
		const reply = screen.getAllByRole("button", { name: /^Reply to / })[0];
		if (reply === undefined) throw new Error("no Reply button");
		fireEvent.click(reply);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "Thanks" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({ note_kind: "progress", text: "Thanks", reply_to: "n1" });
	});

	it("keeps each workspace's drafts apart, and a workspace draft is not the default one", () => {
		localStorage.clear();
		window.history.replaceState({}, "", "/ui/w/udl/p/orch/tasks/1");
		const add = vi.fn(async () => {});
		const inWorkspace = render(<Comments notes={[]} onAdd={add} item="task:1" />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "In udl" },
		});
		expect(localStorage.getItem("udl-comments-draft:task:1:udl")).not.toBeNull();
		expect(localStorage.getItem("udl-comments-draft:task:1")).toBeNull();
		inWorkspace.unmount();

		window.history.replaceState({}, "", "/ui/w/default/p/orch/tasks/1");
		render(<Comments notes={[]} onAdd={add} item="task:1" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "");
		window.history.replaceState({}, "", "/");
	});

	it("keeps a draft per item until sent", async () => {
		const add = vi.fn(async () => {});
		const first = render(<Comments notes={[]} onAdd={add} item="task:1" />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "Half a thought" },
		});
		first.unmount();
		render(<Comments notes={[]} onAdd={add} item="task:1" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"Half a thought",
		);
	});

	it("offers models in a group of their own, then keys, on @", async () => {
		render(<Comments notes={[]} onAdd={async () => {}} item="task:3" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		const models = await screen.findByRole("region", { name: "Models" });
		expect(within(models).getByRole("button", { name: /sonnet/ })).toBeTruthy();
		const keys = screen.getByRole("region", { name: "Keys" });
		expect(within(keys).getByRole("button", { name: "@26.1" })).toBeTruthy();
	});

	it("returns focus and the caret to the comment box at once when a mention is picked", async () => {
		render(<Comments notes={[]} onAdd={async () => {}} item="focus" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Look at @so", selectionStart: 11 } });
		const model = await screen.findByRole("button", { name: /sonnet/ });
		model.focus();
		fireEvent.click(model);
		expect(document.activeElement).toBe(box);
		expect(box).toHaveProperty("value", "Look at @sonnet ");
		expect(box).toHaveProperty("selectionStart", "Look at @sonnet ".length);
		expect(box).toHaveProperty("selectionEnd", "Look at @sonnet ".length);
	});

	it("opens @ at once with the names remembered here, then corrects them", async () => {
		localStorage.setItem("udl-comment-models:udl", JSON.stringify(["remembered"]));
		let finish: ((read: MentionSource) => void) | undefined;
		const source = vi.fn(
			() =>
				new Promise<MentionSource>((resolve) => {
					finish = resolve;
				}),
		);
		render(
			<Comments notes={[]} onAdd={async () => {}} item="task:9" project="udl" source={source} />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		const models = await screen.findByRole("region", { name: "Models" });
		expect(within(models).getByRole("button", { name: /remembered/ })).toBeTruthy();
		finish?.({ models: [MODEL], keys: [] });
		await waitFor(() => {
			expect(within(models).getByRole("button", { name: /sonnet/ })).toBeTruthy();
		});
		expect(localStorage.getItem("udl-comment-models:udl")).toBe(JSON.stringify(["sonnet"]));
	});

	it("asks once more after 3 seconds while renewing, and keeps the pick", async () => {
		let read = 0;
		const source = vi.fn(async (): Promise<MentionSource> => {
			read += 1;
			return {
				models: read === 1 ? [MODEL, { ...MODEL, name: "other" }] : [{ ...MODEL, name: "other" }],
				keys: [],
				renewing: read === 1,
			};
		});
		render(
			<Comments notes={[]} onAdd={async () => {}} item="task:9" project="udl" source={source} />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		await screen.findByRole("button", { name: /sonnet/ });
		expect(source).toHaveBeenCalledTimes(1);
		await waitFor(() => expect(source).toHaveBeenCalledTimes(2), { timeout: 5000 });
		fireEvent.click(screen.getByRole("button", { name: /other/ }));
		expect(box).toHaveProperty("value", "@other ");
		expect(screen.getByRole("button", { name: "Remove @other" })).toBeTruthy();
	});

	it("takes a chat's text back with the names already there, asking nothing more", async () => {
		localStorage.setItem("udl-comment-models:udl", JSON.stringify(["sonnet"]));
		const source = vi.fn(sourceOf());
		const fake = fakeCtx(chatAnswer());
		render(
			<Comments
				ctx={fake.ctx}
				notes={[]}
				onAdd={async () => {}}
				item="task:9"
				project="udl"
				source={source}
			/>,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask", selectionStart: 3 } });
		fireEvent.keyDown(box, { key: "j", metaKey: true });
		await screen.findByRole("region", { name: "Comment chat" });
		const question = await screen.findByRole("textbox", { name: "Question" });
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(question, { target: { value: "Help" } });
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		const answer = await screen.findByRole("region", { name: "Answer" });
		const beforeInsert = source.mock.calls.length;
		fireEvent.click(within(answer).getByRole("button", { name: "Insert" }));
		expect(box).toHaveProperty("value", "AskUse @sonnet here");
		expect(source.mock.calls.length).toBe(beforeInsert);
	});

	it("opens the comment chat, inserts an answer at the cursor and adds its mention", async () => {
		const fake = fakeCtx(chatAnswer());
		render(
			<Comments ctx={fake.ctx} notes={[]} onAdd={async () => {}} item="task:63" project="udl" />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Hello world", selectionStart: 5 } });
		fireEvent.click(screen.getByRole("button", { name: "Chat about this" }));
		const question = await screen.findByRole("textbox", { name: "Question" });
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(question, { target: { value: "Help" } });
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		const answer = await screen.findByRole("region", { name: "Answer" });
		fireEvent.click(within(answer).getByRole("button", { name: "Insert" }));
		expect(box).toHaveProperty("value", "HelloUse @sonnet here world");
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		});
	});

	it("asks about selected text and replaces then undoes the draft", async () => {
		const fake = fakeCtx(chatAnswer());
		render(
			<Comments
				ctx={fake.ctx}
				notes={[
					{
						id: "n1",
						at: "2026-11-24T01:00:00Z",
						author: "claude",
						note_kind: "review",
						text: "selected text",
					},
				]}
				onAdd={async () => {}}
				item="task:64"
				project="udl"
				source={sourceOf()}
			/>,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		const spy = vi
			.spyOn(window, "getSelection")
			.mockReturnValue({ toString: () => "selected text" } as unknown as Selection);
		fireEvent.mouseUp(document);
		spy.mockRestore();
		const ask = await screen.findByRole("button", { name: "Ask about this" });
		fireEvent.click(ask);
		expect(await screen.findByText("Quoted: selected text")).toBeTruthy();
		const question = await screen.findByRole("textbox", { name: "Question" });
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(question, { target: { value: "Help" } });
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		const answer = await screen.findByRole("region", { name: "Answer" });
		fireEvent.click(within(answer).getByRole("button", { name: "Replace my draft" }));
		fireEvent.click(screen.getByRole("button", { name: "Accept" }));
		expect(box).toHaveProperty("value", "Use @sonnet here");
		fireEvent.click(screen.getByRole("button", { name: "Undo" }));
		expect(box).toHaveProperty("value", "Ask @sonnet ");
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
	});

	it("takes the spec from its props, not a second read, and keeps Ask about this inside a narrow window", async () => {
		const originalWidth = window.innerWidth;
		Object.defineProperty(window, "innerWidth", { configurable: true, value: 360 });
		try {
			const fake = fakeCtx(chatAnswer());
			render(
				<Comments
					ctx={fake.ctx}
					notes={[
						{
							id: "n1",
							at: "2026-11-24T01:00:00Z",
							author: "claude",
							note_kind: "review",
							text: "other text",
						},
					]}
					onAdd={async () => {}}
					item="task:64"
					project="udl"
					spec="selected text"
					source={sourceOf()}
				/>,
			);
			expect(fake.calls.some((one) => one.name === "orch_get_task")).toBe(false);
			const spy = vi.spyOn(window, "getSelection").mockReturnValue({
				toString: () => "selected text",
				getRangeAt: () => ({ getBoundingClientRect: () => ({ left: 350, bottom: 20 }) }),
			} as unknown as Selection);
			fireEvent.mouseUp(document);
			spy.mockRestore();
			const ask = await screen.findByRole("button", { name: "Ask about this" });
			expect(Number.parseFloat(ask.style.left)).toBeLessThanOrEqual(220);
		} finally {
			Object.defineProperty(window, "innerWidth", { configurable: true, value: originalWidth });
		}
	});

	it("opens the comment chat on a page with no project and survives a failing model list", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_mentionable") throw new Error("models failed");
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") return { id: "c-1", state: "idle", events: [] };
			if (name === "orch_chat_send") return { id: "c-1", state: "idle", events: [] };
			if (name === "orch_chat_get") {
				return {
					id: "c-1",
					state: "idle",
					events: [{ kind: "text_delta", text: "No mention here" }],
				};
			}
			return {};
		});
		render(<Comments ctx={fake.ctx} notes={[]} onAdd={async () => {}} page="page" />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Before", selectionStart: 0 } });
		fireEvent.keyDown(box, { key: "j", metaKey: true });
		expect(await screen.findByRole("region", { name: "Comment chat" })).toBeTruthy();
		const answer = await (async () => {
			const question = await screen.findByRole("textbox", { name: "Question" });
			fireEvent.change(question, { target: { value: "Help" } });
			return question;
		})();
		expect(answer).toBeTruthy();
	});

	it("reads odd drafts, invalid dates and mentions at the edges, and ignores Ctrl+J without a context", async () => {
		localStorage.setItem(
			"udl-comments-draft:task:66",
			JSON.stringify({ text: 3, kind: "bogus", reply_to: 4, mentions: [1] }),
		);
		const notes = [
			{
				id: "n-bad",
				at: "not-a-date",
				author: "a",
				note_kind: "progress",
				text: "Old",
				mentions: [{ kind: "model", model: "sonnet" }],
			},
		];
		const { rerender } = render(
			<Comments ctx={undefined} notes={notes} onAdd={async () => {}} item="task:66" />,
		);
		expect(screen.getByText("not-a-date")).toBeTruthy();
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "");
		fireEvent.keyDown(screen.getByRole("textbox", { name: "Comment" }), {
			key: "J",
			ctrlKey: true,
		});
		expect(screen.queryByRole("region", { name: "Comment chat" })).toBeNull();
		const fake = fakeCtx(chatAnswer());
		rerender(
			<Comments
				ctx={fake.ctx}
				notes={notes}
				onAdd={async () => {}}
				item="task:66"
				source={sourceOf()}
			/>,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@so", selectionStart: 3 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		fireEvent.change(box, { target: { value: "@sonnet ", selectionStart: 8 } });
		fireEvent.change(box, { target: { value: "@so", selectionStart: 3 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		// The mention is already there and already picked.
		expect(box).toHaveProperty("value", "@sonnet ");
	});

	it("picks a model before a space, inserts a mention-free answer and opens a chat for a page", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_chat_list") return { items: [] };
			if (name === "orch_chat_start") return { id: "c-1", state: "idle", events: [] };
			if (name === "orch_chat_send") return { id: "c-1", state: "idle", events: [] };
			if (name === "orch_chat_get") {
				return {
					id: "c-1",
					state: "idle",
					events: [{ kind: "text_delta", text: "Plain answer" }],
				};
			}
			return {};
		});
		render(
			<Comments ctx={fake.ctx} notes={[]} onAdd={async () => {}} page="page" source={sourceOf()} />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so tail", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "Ask @sonnet tail");
		fireEvent.click(screen.getByRole("button", { name: "Chat about this" }));
		const question = await screen.findByRole("textbox", { name: "Question" });
		await waitFor(() => {
			expect(screen.getByRole("combobox", { name: "Model" })).toHaveProperty("value", "sonnet");
		});
		fireEvent.change(question, { target: { value: "Help" } });
		fireEvent.click(screen.getByRole("button", { name: "Send" }));
		const answer = await screen.findByRole("region", { name: "Answer" });
		fireEvent.click(within(answer).getByRole("button", { name: "Insert" }));
		expect(box).toHaveProperty("value", "Ask @sonnet Plain answertail");
	});

	it("opens the comment chat with Ctrl+J inside the box", async () => {
		const fake = fakeCtx(chatAnswer());
		render(<Comments ctx={fake.ctx} notes={[]} onAdd={async () => {}} item="task:65" />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.keyDown(box, { key: "j", ctrlKey: true });
		expect(await screen.findByRole("region", { name: "Comment chat" })).toBeTruthy();
	});

	it("turns a picked model into a chip and sends only what was picked", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="task:4" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		expect(box).toHaveProperty("value", "Ask @sonnet ");
		fireEvent.change(box, { target: { value: "Ask @sonnet please", selectionStart: 17 } });
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "Ask @sonnet please",
			mentions: ["sonnet"],
		});
	});

	it("deleting a chip takes the mention away, and undo brings it back", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="task:63" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "Ask @sonnet ");
		fireEvent.change(box, { target: { value: "Ask @sonnet please", selectionStart: 17 } });
		fireEvent.click(screen.getByRole("button", { name: "Remove @sonnet" }));
		expect(screen.queryByRole("button", { name: "Remove @sonnet" })).toBeNull();
		expect(box).toHaveProperty("value", "Ask please");
		fireEvent.click(screen.getByRole("button", { name: "Undo" }));
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		expect(box).toHaveProperty("value", "Ask @sonnet please");
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "Ask @sonnet please",
			mentions: ["sonnet"],
		});
	});

	it("takes the name out of the text when the chip is removed, with one of the two spaces", async () => {
		render(<Comments notes={[]} onAdd={async () => {}} item="remove-space" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Look at @so", selectionStart: 11 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "Look at @sonnet ");
		fireEvent.change(box, { target: { value: "Look at @sonnet please", selectionStart: 22 } });
		fireEvent.click(screen.getByRole("button", { name: "Remove @sonnet" }));
		expect(box).toHaveProperty("value", "Look at please");
		fireEvent.click(screen.getByRole("button", { name: "Undo" }));
		expect(box).toHaveProperty("value", "Look at @sonnet please");
	});

	it("removes the chip when the last @name leaves the text, but not while one remains", async () => {
		render(<Comments notes={[]} onAdd={async () => {}} item="gone" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@so", selectionStart: 3 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "@sonnet ");
		fireEvent.change(box, { target: { value: "@sonnet @so", selectionStart: 11 } });
		const models = await screen.findByRole("region", { name: "Models" });
		fireEvent.click(within(models).getByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "@sonnet @sonnet ");
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		fireEvent.change(box, { target: { value: "@sonnet @sonne", selectionStart: 15 } });
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		fireEvent.change(box, { target: { value: "@sonne @sonne", selectionStart: 14 } });
		expect(screen.queryByRole("button", { name: "Remove @sonnet" })).toBeNull();
	});

	it("tells sonnet from sonnet-5 when one name is a prefix of another", async () => {
		const longer: Mentionable = { ...MODEL, name: "sonnet-5" };
		render(
			<Comments
				notes={[]}
				onAdd={async () => {}}
				item="prefix"
				source={sourceOf([MODEL, longer], [])}
			/>,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@so", selectionStart: 3 } });
		const models = await screen.findByRole("region", { name: "Models" });
		fireEvent.click(within(models).getByRole("button", { name: /^sonnet local/ }));
		expect(box).toHaveProperty("value", "@sonnet ");
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		fireEvent.change(box, { target: { value: "@sonnet-5 ", selectionStart: 10 } });
		expect(screen.queryByRole("button", { name: "Remove @sonnet" })).toBeNull();
		fireEvent.change(box, { target: { value: "@so", selectionStart: 3 } });
		const again = await screen.findByRole("region", { name: "Models" });
		fireEvent.click(within(again).getByRole("button", { name: /^sonnet-5 local/ }));
		expect(box).toHaveProperty("value", "@sonnet-5 ");
		expect(screen.getByRole("button", { name: "Remove @sonnet-5" })).toBeTruthy();
		fireEvent.change(box, { target: { value: "@sonnet ", selectionStart: 8 } });
		expect(screen.queryByRole("button", { name: "Remove @sonnet-5" })).toBeNull();
	});

	it("ends a mention before a full stop, but not before a name that continues", async () => {
		const gpt: Mentionable = { ...MODEL, name: "gpt-5", model: "gpt-5" };
		const add = vi.fn(async () => {});
		render(
			<Comments notes={[]} onAdd={add} item="punctuation" source={sourceOf([MODEL, gpt], [])} />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /^sonnet local/ }));
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		fireEvent.change(box, { target: { value: "Ask @sonnet.", selectionStart: 12 } });
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		fireEvent.change(box, { target: { value: "@gp", selectionStart: 3 } });
		const models = await screen.findByRole("region", { name: "Models" });
		fireEvent.click(within(models).getByRole("button", { name: /^gpt-5 local/ }));
		expect(screen.getByRole("button", { name: "Remove @gpt-5" })).toBeTruthy();
		fireEvent.change(box, { target: { value: "@gpt-5.1", selectionStart: 8 } });
		expect(screen.queryByRole("button", { name: "Remove @gpt-5" })).toBeNull();
	});

	it("brings a mention back when the text it was deleted from is brought back", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="undo-text" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "Ask @sonnet ");
		fireEvent.change(box, { target: { value: "Ask please", selectionStart: 10 } });
		expect(screen.queryByRole("button", { name: "Remove @sonnet" })).toBeNull();
		fireEvent.change(box, { target: { value: "Ask @sonnet please", selectionStart: 17 } });
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "Ask @sonnet please",
			mentions: ["sonnet"],
		});
	});

	it("@name typed or pasted without picking is plain text and gives no mention", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="task:6" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@sonnet are you there?", selectionStart: 24 } });
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "@sonnet are you there?",
		});
	});

	it("shows keys alone when there is no model to ask", async () => {
		render(
			<Comments notes={[]} onAdd={async () => {}} item="task:7" source={sourceOf([], ["26.1"])} />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		await screen.findByRole("region", { name: "Keys" });
		expect(screen.queryByRole("region", { name: "Models" })).toBeNull();
	});

	it("says when nothing matches @", async () => {
		render(<Comments notes={[]} onAdd={async () => {}} item="task:8" source={sourceOf([], [])} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@zzz", selectionStart: 4 } });
		expect(await screen.findByText("Nothing matches @zzz.")).toBeTruthy();
	});

	it("keeps the text and says why when a picked model went away before sending", async () => {
		const add = vi.fn(async () => {
			throw new Error("You cannot mention 'sonnet' here");
		});
		render(<Comments notes={[]} onAdd={add} item="task:9" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@so", selectionStart: 3 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		fireEvent.change(box, { target: { value: "still here", selectionStart: 10 } });
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(await screen.findByText("You cannot mention 'sonnet' here")).toBeTruthy();
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "still here");
	});

	it("draws a reply whose reply_to names a reply", () => {
		render(
			<Comments
				notes={[
					...NOTES,
					{
						id: "n3",
						at: "2026-11-24T03:00:00Z",
						author: "claude",
						note_kind: "progress",
						text: "A reply to the reply.",
						reply_to: "n2",
					},
				]}
			/>,
		);
		expect(screen.getByRole("list", { name: "Comments" }).textContent).toContain(
			"A reply to the reply.",
		);
	});

	it("keeps each item's draft with its mentions and reply, and stores nothing for an empty one", async () => {
		localStorage.clear();
		const add = vi.fn(async () => {});
		const first = render(<Comments notes={NOTES} onAdd={add} item="task:d1" source={sourceOf()} />);
		expect(localStorage.getItem("udl-comments-draft:task:d1")).toBeNull();
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "Ask @sonnet ");
		fireEvent.change(box, { target: { value: "Ask @sonnet please", selectionStart: 17 } });
		fireEvent.click(screen.getByRole("button", { name: "Reply to claude: Reviewed." }));
		first.unmount();

		const second = render(
			<Comments notes={NOTES} onAdd={add} item="task:d2" source={sourceOf()} />,
		);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "");
		expect(localStorage.getItem("udl-comments-draft:task:d2")).toBeNull();
		second.unmount();

		render(<Comments notes={NOTES} onAdd={add} item="task:d1" source={sourceOf()} />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"Ask @sonnet please",
		);
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		expect(screen.getByText(/Replying to claude/)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "Ask @sonnet please",
			reply_to: "n1",
			mentions: ["sonnet"],
		});
		await waitFor(() => {
			expect(localStorage.getItem("udl-comments-draft:task:d1")).toBeNull();
		});
	});

	it("stores no draft for an empty box and removes it when sent", async () => {
		localStorage.clear();
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="task:empty" />);
		expect(localStorage.getItem("udl-comments-draft:task:empty")).toBeNull();
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "hello", selectionStart: 5 } });
		expect(localStorage.getItem("udl-comments-draft:task:empty")).not.toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		await Promise.resolve();
		expect(add).toHaveBeenCalledWith({ note_kind: "progress", text: "hello" });
		await waitFor(() => {
			expect(localStorage.getItem("udl-comments-draft:task:empty")).toBeNull();
		});
	});

	it("names each Reply button with at most the first 60 characters of a long note, cut at a word", () => {
		const text =
			"This note is long enough that reading all of it in the Reply button would take too long for a screen reader.";
		const expected = text.slice(0, 60);
		const cut = expected.slice(0, expected.lastIndexOf(" "));
		render(
			<Comments
				notes={[
					{
						id: "long",
						at: "2026-11-24T01:00:00Z",
						author: "claude",
						note_kind: "review",
						text,
					},
				]}
				onAdd={async () => {}}
			/>,
		);
		const reply = screen.getByRole("button", { name: `Reply to claude: ${cut}` });
		expect(reply.getAttribute("aria-label")).toBe(`Reply to claude: ${cut}`);
		expect(cut.length).toBeLessThanOrEqual(60);
		expect(text[cut.length]).toBe(" ");
	});

	it("reads the stored draft once, not on every drawing", () => {
		localStorage.clear();
		const getItem = vi.spyOn(Storage.prototype, "getItem");
		const { rerender } = render(<Comments notes={NOTES} onAdd={async () => {}} item="task:lazy" />);
		const draftReads = () =>
			getItem.mock.calls.filter(([key]) => key === "udl-comments-draft:task:lazy").length;
		const reads = draftReads();
		expect(reads).toBeGreaterThanOrEqual(1);
		rerender(<Comments notes={NOTES} onAdd={async () => {}} item="task:lazy" />);
		rerender(<Comments notes={NOTES} onAdd={async () => {}} item="task:lazy" />);
		expect(draftReads()).toBe(reads);
		getItem.mockRestore();
	});

	it("names each Reply button after its note, says whom it answers and focuses the box", () => {
		render(<Comments notes={NOTES} onAdd={async () => {}} />);
		const reply = screen.getByRole("button", { name: "Reply to claude: Reviewed." });
		fireEvent.click(reply);
		expect(screen.getByText(/Replying to claude/)).toBeTruthy();
		expect(document.activeElement).toBe(screen.getByRole("textbox", { name: "Comment" }));
	});

	it("shows whether a model costs money, is free, or is unknown", async () => {
		render(
			<Comments
				notes={[]}
				onAdd={async () => {}}
				item="task:cost"
				source={sourceOf(
					[
						{ ...MODEL, name: "free-one", costs_money: false },
						{ ...MODEL, name: "unknown-one", costs_money: null },
					],
					[],
				)}
			/>,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		const models = await screen.findByRole("region", { name: "Models" });
		expect(within(models).getByRole("button", { name: /free-one/ }).textContent).toContain("free");
		expect(within(models).getByRole("button", { name: /unknown-one/ }).textContent).toContain(
			"cost unknown",
		);
	});

	it("reads a missing cost as unknown", () => {
		const models = mentionablesOf({
			models: [{ name: "sonnet", kind: "model", runner: "claude-code", host: "local", model: "m" }],
		});
		expect(models[0]?.costs_money).toBeNull();
	});

	it("reads the mentionable answer as models", () => {
		const models = mentionablesOf({
			models: [{ name: "sonnet", kind: "model", runner: "claude-code", host: "local", model: "m" }],
		});
		expect(models).toHaveLength(1);
		expect(models[0]?.name).toBe("sonnet");
	});

	it("reads empty places and both costs from the mentionable answer", () => {
		const models = mentionablesOf({
			models: [
				{
					name: "paid",
					kind: "model",
					runner: "",
					provider: "openai",
					host: "",
					model: "m",
					costs_money: true,
				},
				{
					name: "free",
					kind: "model",
					runner: "claude-code",
					provider: "",
					host: "local",
					model: "m",
					costs_money: false,
				},
			],
		});
		expect(models[0]).toMatchObject({
			runner: null,
			provider: "openai",
			host: null,
			costs_money: true,
		});
		expect(models[1]).toMatchObject({
			runner: "claude-code",
			provider: null,
			host: "local",
			costs_money: false,
		});
	});

	it("keeps a draft for the page when there is no item", () => {
		localStorage.clear();
		render(<Comments notes={[]} onAdd={async () => {}} />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "page thought" },
		});
		expect(localStorage.getItem("udl-comments-draft:page")).toContain("page thought");
	});

	it("cuts a Reply label at 60 characters when the first 60 have no space", () => {
		const text = "a".repeat(70);
		render(
			<Comments
				notes={[
					{
						id: "longword",
						at: "2026-11-24T01:00:00Z",
						author: "claude",
						note_kind: "review",
						text,
					},
				]}
				onAdd={async () => {}}
			/>,
		);
		expect(screen.getByRole("button", { name: `Reply to claude: ${"a".repeat(60)}` })).toBeTruthy();
	});

	it("ignores a draft that is not valid JSON, or not an object, or has wrong field types", () => {
		localStorage.clear();
		localStorage.setItem("udl-comments-draft:bad", "{not json");
		const first = render(<Comments notes={[]} onAdd={async () => {}} item="bad" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "");
		first.unmount();

		localStorage.setItem("udl-comments-draft:null", "null");
		const second = render(<Comments notes={[]} onAdd={async () => {}} item="null" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "");
		second.unmount();

		localStorage.setItem(
			"udl-comments-draft:wrong",
			JSON.stringify({
				text: "@sonnet",
				kind: "unknown",
				reply_to: 7,
				mentions: [3, "sonnet"],
			}),
		);
		const third = render(<Comments notes={[]} onAdd={async () => {}} item="wrong" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "@sonnet");
		expect(screen.getByRole("combobox", { name: "Kind" })).toHaveProperty("value", "progress");
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		expect(screen.queryByText(/Replying to/)).toBeNull();
		third.unmount();

		localStorage.setItem(
			"udl-comments-draft:nomentions",
			JSON.stringify({ text: "hi", mentions: 4 }),
		);
		render(<Comments notes={[]} onAdd={async () => {}} item="nomentions" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "hi");
		expect(screen.queryByText(/^@/)).toBeNull();
	});

	it("loads the new item's draft, kind, reply and mentions when the item changes", () => {
		localStorage.clear();
		localStorage.setItem(
			"udl-comments-draft:b",
			JSON.stringify({
				text: "@sonnet second",
				kind: "review",
				reply_to: "n1",
				mentions: ["sonnet"],
			}),
		);
		const add = vi.fn(async () => {});
		const { rerender } = render(
			<Comments notes={NOTES} onAdd={add} item="a" source={sourceOf()} />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "first" } });
		rerender(<Comments notes={NOTES} onAdd={add} item="b" source={sourceOf()} />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"@sonnet second",
		);
		expect(screen.getByRole("combobox", { name: "Kind" })).toHaveProperty("value", "review");
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		expect(screen.getByText(/Replying to claude/)).toBeTruthy();
	});

	it("draws an orphan reply as a top note, and shows who was asked on a note", () => {
		render(
			<Comments
				notes={[
					{
						id: "orphan",
						at: "2026-11-24T01:00:00Z",
						author: "claude",
						note_kind: "progress",
						text: "No parent here.",
						reply_to: "missing",
					},
					{
						at: "2026-11-24T02:00:00Z",
						author: "claude",
						note_kind: "progress",
						text: "Asked a model.",
						mentions: [{ kind: "model", model: "sonnet" }],
					},
				]}
			/>,
		);
		const list = screen.getByRole("list", { name: "Comments" });
		expect(list.textContent).toContain("No parent here.");
		expect(screen.getByText("Asked @sonnet")).toBeTruthy();
	});

	it("says whom a reply answers when that note is gone, and cancels the reply", async () => {
		localStorage.clear();
		localStorage.setItem(
			"udl-comments-draft:gone",
			JSON.stringify({ text: "reply", reply_to: "gone-id" }),
		);
		render(<Comments notes={NOTES} onAdd={async () => {}} item="gone" />);
		expect(screen.getByText(/Replying to a note/)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Cancel reply" }));
		expect(screen.queryByText(/Replying to/)).toBeNull();
	});

	it("says why when the mention source fails", async () => {
		const source = vi.fn(async () => {
			throw new Error("the list is unavailable");
		});
		render(<Comments notes={[]} onAdd={async () => {}} item="fail-source" source={source} />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "@", selectionStart: 1 },
		});
		expect(await screen.findByText("the list is unavailable")).toBeTruthy();
	});

	it("does not update the source after unmount, and offers nothing without a source", async () => {
		let finish: ((source: MentionSource) => void) | undefined;
		const source = vi.fn(
			() =>
				new Promise<MentionSource>((resolve) => {
					finish = resolve;
				}),
		);
		const first = render(
			<Comments notes={[]} onAdd={async () => {}} item="late" source={source} />,
		);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "@", selectionStart: 1 },
		});
		first.unmount();
		finish?.({ models: [MODEL], keys: [] });
		await Promise.resolve();

		render(<Comments notes={[]} onAdd={async () => {}} item="no-source" />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "@", selectionStart: 1 },
		});
		expect(screen.queryByRole("region", { name: "Completions" })).toBeNull();
	});

	it("says when an empty source matches nothing, and closes the picker with Escape", async () => {
		render(
			<Comments notes={[]} onAdd={async () => {}} item="empty-source" source={sourceOf([], [])} />,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		expect(await screen.findByText("Nothing matches @.")).toBeTruthy();
		fireEvent.keyDown(box, { key: "Escape" });
		expect(screen.queryByText("Nothing matches @.")).toBeNull();
	});

	it("picks a key with the mouse, and keeps one chip when the same model is picked twice", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="mouse" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@2", selectionStart: 2 } });
		fireEvent.click(await screen.findByRole("button", { name: "@26.1" }));
		expect(box).toHaveProperty("value", "@26.1 ");
		fireEvent.change(box, { target: { value: "@26.1 @so", selectionStart: 10 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "@26.1 @sonnet ");
		fireEvent.change(box, { target: { value: "@26.1 @sonnet @so", selectionStart: 17 } });
		const models = await screen.findByRole("region", { name: "Models" });
		fireEvent.click(within(models).getByRole("button", { name: /sonnet/ }));
		expect(screen.getAllByRole("button", { name: "Remove @sonnet" })).toHaveLength(1);
		expect(box).toHaveProperty("value", "@26.1 @sonnet @sonnet ");
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "@26.1 @sonnet @sonnet ",
			mentions: ["sonnet"],
		});
	});

	it("sends nothing for an empty box, and works without localStorage", async () => {
		const add = vi.fn(async () => {});
		const first = render(<Comments notes={[]} onAdd={add} item="blank" />);
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).not.toHaveBeenCalled();
		first.unmount();

		vi.stubGlobal("localStorage", undefined);
		try {
			render(<Comments notes={[]} onAdd={add} item="nostore" />);
			const box = screen.getByRole("textbox", { name: "Comment" });
			fireEvent.change(box, { target: { value: "still works", selectionStart: null } });
			fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
			await waitFor(() => {
				expect(add).toHaveBeenCalledWith({ note_kind: "progress", text: "still works" });
			});
		} finally {
			vi.unstubAllGlobals();
		}
	});

	it("draws a note without an id, with no Reply button", () => {
		render(
			<Comments
				notes={[
					{
						at: "2026-11-24T01:00:00Z",
						author: "claude",
						note_kind: "progress",
						text: "An old note with no id.",
					},
				]}
				onAdd={async () => {}}
			/>,
		);
		expect(screen.getByText("An old note with no id.")).toBeTruthy();
		expect(screen.queryByRole("button", { name: /^Reply to / })).toBeNull();
	});

	it("clears the draft state when the item changes to one without a draft", () => {
		localStorage.clear();
		localStorage.setItem(
			"udl-comments-draft:has",
			JSON.stringify({
				text: "@sonnet draft",
				kind: "review",
				reply_to: "n1",
				mentions: ["sonnet"],
			}),
		);
		const { rerender } = render(
			<Comments notes={NOTES} onAdd={async () => {}} item="has" source={sourceOf()} />,
		);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"@sonnet draft",
		);
		rerender(<Comments notes={NOTES} onAdd={async () => {}} item="none" source={sourceOf()} />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "");
		expect(screen.getByRole("combobox", { name: "Kind" })).toHaveProperty("value", "progress");
		expect(screen.queryByRole("button", { name: "Remove @sonnet" })).toBeNull();
		expect(screen.queryByText(/Replying to/)).toBeNull();
	});

	it("does not set an error from a failed source after unmount", async () => {
		let fail: ((error: Error) => void) | undefined;
		const source = vi.fn(
			() =>
				new Promise<MentionSource>((_resolve, reject) => {
					fail = reject;
				}),
		);
		const first = render(
			<Comments notes={[]} onAdd={async () => {}} item="late-fail" source={source} />,
		);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "@", selectionStart: 1 },
		});
		first.unmount();
		fail?.(new Error("too late"));
		await Promise.resolve();
		expect(screen.queryByText("too late")).toBeNull();
	});

	it("ignores a second click while a comment is being sent", async () => {
		let finish: (() => void) | undefined;
		const add = vi.fn(
			() =>
				new Promise<void>((resolve) => {
					finish = resolve;
				}),
		);
		render(<Comments notes={[]} onAdd={add} item="busy" />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "once", selectionStart: 4 } });
		const button = screen.getByRole("button", { name: "Add comment" });
		fireEvent.click(button);
		fireEvent.click(button);
		expect(add).toHaveBeenCalledTimes(1);
		finish?.();
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "Add comment" })).toHaveProperty("disabled", true);
		});
	});

	it("keeps the picker open for other keys, and reads the caret when the selection moves", async () => {
		render(<Comments notes={[]} onAdd={async () => {}} item="keys" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		await screen.findByRole("region", { name: "Models" });
		fireEvent.keyDown(box, { key: "a" });
		expect(screen.getByRole("region", { name: "Models" })).toBeTruthy();
		fireEvent.select(box);
		expect(screen.getByRole("region", { name: "Models" })).toBeTruthy();
	});

	it("empties the box at once and keeps what was typed while sending (66.1)", async () => {
		let finish: (() => void) | undefined;
		const add = vi.fn(
			() =>
				new Promise<void>((resolve) => {
					finish = resolve;
				}),
		);
		const first = render(<Comments notes={[]} onAdd={add} item="held-success" />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "First", selectionStart: 5 } });
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(box).toHaveProperty("value", "");
		fireEvent.change(box, { target: { value: "Second", selectionStart: 6 } });
		finish?.();
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "Add comment" })).toHaveProperty("disabled", false);
		});
		expect(box).toHaveProperty("value", "Second");
		first.unmount();
		render(<Comments notes={[]} onAdd={add} item="held-success" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "Second");
	});

	it("brings a failed comment back in front of what was typed since, with its mentions and reply", async () => {
		let fail: ((error: Error) => void) | undefined;
		const add = vi.fn(
			() =>
				new Promise<void>((_resolve, reject) => {
					fail = reject;
				}),
		);
		render(<Comments notes={NOTES} onAdd={add} item="held-failure" source={sourceOf()} />);
		const reply = screen.getAllByRole("button", { name: /^Reply to / })[0];
		if (reply === undefined) throw new Error("no Reply button");
		fireEvent.click(reply);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(box).toHaveProperty("value", "Ask @sonnet ");
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(box).toHaveProperty("value", "");
		fireEvent.change(box, { target: { value: "again", selectionStart: 5 } });
		fail?.(new Error("boom"));
		await waitFor(() => {
			expect(screen.getByText("boom")).toBeTruthy();
		});
		expect(box).toHaveProperty("value", "Ask @sonnet again");
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		expect(screen.getByText(/Replying to claude/)).toBeTruthy();
	});

	it("keeps a failed comment for its own item when another item was opened meanwhile", async () => {
		let fail: ((error: Error) => void) | undefined;
		const add = vi.fn(
			() =>
				new Promise<void>((_resolve, reject) => {
					fail = reject;
				}),
		);
		const view = render(<Comments notes={[]} onAdd={add} item="held-first" />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "First text", selectionStart: 10 },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		view.rerender(<Comments notes={[]} onAdd={add} item="held-second" />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "Second text", selectionStart: 11 },
		});
		fail?.(new Error("boom"));
		await waitFor(() => {
			expect(
				screen.getByText(/Your comment on held-first wasn't sent and is kept there: boom/),
			).toBeTruthy();
		});
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "Second text");
		view.rerender(<Comments notes={[]} onAdd={add} item="held-first" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "First text");
	});

	it("keeps a failed comment when the page was left meanwhile (66.1)", async () => {
		let fail: ((error: Error) => void) | undefined;
		const add = vi.fn(
			() =>
				new Promise<void>((_resolve, reject) => {
					fail = reject;
				}),
		);
		const view = render(
			<Comments notes={NOTES} onAdd={add} item="left-page" source={sourceOf()} />,
		);
		const reply = screen.getAllByRole("button", { name: /^Reply to / })[0];
		if (reply === undefined) throw new Error("no Reply button");
		fireEvent.click(reply);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 7 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		view.unmount();
		fail?.(new Error("boom"));
		await waitFor(() => {
			expect(localStorage.getItem("udl-comments-draft:left-page")).toContain("Ask @sonnet");
		});
		render(<Comments notes={NOTES} onAdd={add} item="left-page" source={sourceOf()} />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"Ask @sonnet ",
		);
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
		expect(screen.getByText(/Replying to claude/)).toBeTruthy();
	});

	it("puts a line break between a failed comment and what was typed since when needed (66.1)", async () => {
		let fail: ((error: Error) => void) | undefined;
		const add = vi.fn(
			() =>
				new Promise<void>((_resolve, reject) => {
					fail = reject;
				}),
		);
		render(<Comments notes={[]} onAdd={add} item="line-break" />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "First", selectionStart: 5 } });
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		fireEvent.change(box, { target: { value: "Second", selectionStart: 6 } });
		fail?.(new Error("boom"));
		await waitFor(() => {
			expect(screen.getByText("boom")).toBeTruthy();
		});
		expect(box).toHaveProperty("value", "First\nSecond");
		expect(box).toHaveProperty("selectionStart", 12);
	});

	it("puts a line break when another item receives the failed comment (66.1)", async () => {
		let fail: ((error: Error) => void) | undefined;
		const add = vi.fn(
			() =>
				new Promise<void>((_resolve, reject) => {
					fail = reject;
				}),
		);
		const view = render(<Comments notes={[]} onAdd={add} item="draft-first" />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "First", selectionStart: 5 },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		view.rerender(<Comments notes={[]} onAdd={add} item="draft-second" />);
		localStorage.setItem(
			"udl-comments-draft:draft-first",
			JSON.stringify({ text: "Second", kind: "progress", reply_to: null, mentions: [] }),
		);
		fail?.(new Error("boom"));
		await waitFor(() => {
			expect(screen.getByText(/Your comment on draft-first wasn't sent/)).toBeTruthy();
		});
		view.rerender(<Comments notes={[]} onAdd={add} item="draft-first" />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"First\nSecond",
		);
	});

	it("names where each model runs and says when it is paid", async () => {
		render(
			<Comments
				notes={[]}
				onAdd={async () => {}}
				item="where"
				source={sourceOf(
					[
						{ ...MODEL, name: "provider-one", host: null, provider: "openai", costs_money: true },
						{ ...MODEL, name: "runner-one", host: null, provider: null, runner: "claude-code" },
					],
					[],
				)}
			/>,
		);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@", selectionStart: 1 } });
		const models = await screen.findByRole("region", { name: "Models" });
		const paid = within(models).getByRole("button", { name: /provider-one/ });
		expect(paid.textContent).toContain("openai");
		expect(paid.textContent).toContain("paid");
		const runner = within(models).getByRole("button", { name: /runner-one/ });
		expect(runner.textContent).toContain("claude-code");
	});

	it("shows a mention run answering with Stop, and calls it", async () => {
		const stop = vi.fn(async () => {});
		const note: Note = {
			id: "n1",
			at: "2026-11-24T01:00:00Z",
			author: "claude",
			note_kind: "review",
			text: "Reviewed.",
			runs: [
				{
					id: "r1",
					note: "n1",
					project: "udl",
					owner_kind: "task",
					owner_key: "1",
					model: { kind: "model", model: "opus" },
					name: "Opus",
					state: "answering",
					asked_by: "user:me",
					started_at: "2026-11-24T01:00:00Z",
					answered_at: null,
					ended_at: null,
					error: "",
					answer_note: null,
					tokens_in: null,
					tokens_out: null,
					cost_usd: null,
				},
			],
		};
		render(<Comments notes={[note]} onStopMention={stop} />);
		const group = screen.getByRole("region", { name: "Mention answers" });
		expect(group.textContent).toContain("Opus is answering…");
		fireEvent.click(within(group).getByRole("button", { name: "Stop" }));
		await waitFor(() => expect(stop).toHaveBeenCalledWith("r1"));
	});

	it("shows a failed or stopped run with Try again, and an answered one's tokens and cost", async () => {
		const retry = vi.fn(async () => {});
		const base = {
			note: "n1",
			project: "udl",
			owner_kind: "task",
			owner_key: "1",
			model: { kind: "model", model: "opus" },
			name: "Opus",
			asked_by: "user:me",
			started_at: "2026-11-24T01:00:00Z",
			answered_at: null,
			ended_at: null,
			answer_note: null,
		};
		const note: Note = {
			id: "n1",
			at: "2026-11-24T01:00:00Z",
			author: "claude",
			note_kind: "review",
			text: "Reviewed.",
			runs: [
				{
					...base,
					id: "r1",
					state: "failed",
					error: "it broke",
					tokens_in: null,
					tokens_out: null,
					cost_usd: null,
				},
				{
					...base,
					id: "r2",
					state: "stopped",
					error: "",
					tokens_in: null,
					tokens_out: null,
					cost_usd: null,
				},
				{
					...base,
					id: "r3",
					state: "answered",
					error: "",
					tokens_in: 12,
					tokens_out: 3,
					cost_usd: "0.01",
				},
				{
					...base,
					id: "r4",
					state: "answered",
					error: "",
					tokens_in: null,
					tokens_out: null,
					cost_usd: null,
				},
				{
					...base,
					id: "r5",
					state: "waiting",
					error: "",
					tokens_in: null,
					tokens_out: null,
					cost_usd: null,
				},
			],
		};
		render(<Comments notes={[note]} onRetryMention={retry} />);
		const group = screen.getByRole("region", { name: "Mention answers" });
		expect(group.textContent).toContain("Opus could not answer: it broke");
		expect(group.textContent).toContain("Opus was stopped.");
		expect(group.textContent).toContain("Opus: 12 tokens in, 3 tokens out · $0.01");
		expect(group.textContent).toContain("Opus is waiting…");
		const buttons = within(group).getAllByRole("button", { name: "Try again" });
		fireEvent.click(buttons[0] as HTMLElement);
		await waitFor(() => expect(retry).toHaveBeenCalledWith("r1"));
	});
});

describe("putting a chat's answer in the comment (66.4)", () => {
	it("fills the open comment box and its mentions when the chat puts text in", async () => {
		localStorage.clear();
		render(<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		act(() => {
			putInComment("task:udl:9", "From the chat @sonnet");
		});
		await waitFor(() => {
			expect(box).toHaveProperty("value", "From the chat @sonnet");
		});
		expect(screen.getByRole("button", { name: "Remove @sonnet" })).toBeTruthy();
	});
});

describe("a comment draft from the chat window (66.4)", () => {
	it("is there when the page opens later", async () => {
		localStorage.clear();
		putInComment("task:udl:9", "Kept while the page was closed");
		render(<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"Kept while the page was closed",
		);
	});

	it("follows a draft written in another tab", async () => {
		localStorage.clear();
		render(<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		const draft = {
			text: "From the other tab",
			kind: "progress",
			reply_to: null,
			mentions: [],
		};
		localStorage.setItem(draftKey("task:udl:9"), JSON.stringify(draft));
		act(() => {
			window.dispatchEvent(
				new StorageEvent("storage", {
					key: draftKey("task:udl:9"),
					newValue: JSON.stringify(draft),
				}),
			);
		});
		await waitFor(() => {
			expect(box).toHaveProperty("value", "From the other tab");
		});
	});

	it("keeps a taken-over draft after the person types and deletes the same letter", async () => {
		localStorage.clear();
		render(<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "hello" } });
		await waitFor(() => {
			expect(localStorage.getItem(draftKey("task:udl:9"))).toContain("hello");
		});
		const draft = { text: "hello", kind: "progress", reply_to: null, mentions: [] };
		localStorage.setItem(draftKey("task:udl:9"), JSON.stringify(draft));
		act(() => {
			window.dispatchEvent(
				new StorageEvent("storage", {
					key: draftKey("task:udl:9"),
					newValue: JSON.stringify(draft),
				}),
			);
		});
		fireEvent.change(box, { target: { value: "hellox" } });
		await waitFor(() => {
			expect(localStorage.getItem(draftKey("task:udl:9"))).toContain("hellox");
		});
		fireEvent.change(box, { target: { value: "hello" } });
		await waitFor(() => {
			expect(localStorage.getItem(draftKey("task:udl:9"))).toContain('"hello"');
		});
		expect(JSON.parse(localStorage.getItem(draftKey("task:udl:9")) ?? "{}")).toHaveProperty(
			"text",
			"hello",
		);
	});

	it("does not write a taken-over draft back when the page renders again", async () => {
		localStorage.clear();
		const view = render(
			<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />,
		);
		const draft = {
			text: "@sonnet hello",
			kind: "progress",
			reply_to: null,
			mentions: ["sonnet"],
		};
		localStorage.setItem(draftKey("task:udl:9"), JSON.stringify(draft));
		act(() => {
			window.dispatchEvent(
				new StorageEvent("storage", {
					key: draftKey("task:udl:9"),
					newValue: JSON.stringify(draft),
				}),
			);
		});
		await waitFor(() => {
			expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
				"value",
				"@sonnet hello",
			);
		});
		const set = vi.spyOn(Storage.prototype, "setItem");
		view.rerender(
			<Comments
				notes={[{ id: "x", text: "later", author: "user:a" } as never]}
				onAdd={async () => {}}
				item="task:udl:9"
				source={sourceOf()}
			/>,
		);
		await waitFor(() => {
			expect(set.mock.calls.filter(([key]) => key === draftKey("task:udl:9")).length).toBe(0);
		});
		set.mockRestore();
	});

	it("does not write back a draft it only read when two boxes share an item", async () => {
		localStorage.clear();
		render(<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />);
		const first = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(first, { target: { value: "Hello" } });
		await waitFor(() => {
			expect(localStorage.getItem(draftKey("task:udl:9"))).toContain("Hello");
		});
		const set = vi.spyOn(Storage.prototype, "setItem");
		const writes = (): number =>
			set.mock.calls.filter(([key]) => key === draftKey("task:udl:9")).length;
		render(<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />);
		const boxes = screen.getAllByRole("textbox", { name: "Comment" });
		const second = boxes[1] as HTMLElement;
		await waitFor(() => {
			expect(second).toHaveProperty("value", "Hello");
		});
		expect(writes()).toBe(0);
		fireEvent.change(first, { target: { value: "Hello world" } });
		await waitFor(() => {
			expect(localStorage.getItem(draftKey("task:udl:9"))).toContain("Hello world");
		});
		const written = writes();
		expect(written).toBe(1);
		const current = localStorage.getItem(draftKey("task:udl:9")) ?? "";
		act(() => {
			window.dispatchEvent(
				new StorageEvent("storage", { key: draftKey("task:udl:9"), newValue: current }),
			);
		});
		await waitFor(() => {
			expect(second).toHaveProperty("value", "Hello world");
		});
		expect(writes()).toBe(written);
		set.mockRestore();
	});

	it("keeps the draft for an item deleted meanwhile without crashing", async () => {
		localStorage.clear();
		putInComment("task:udl:9", "For an item that is gone");
		render(<Comments notes={[]} onAdd={async () => {}} item="task:udl:9" source={sourceOf()} />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty(
			"value",
			"For an item that is gone",
		);
	});

	const ANSWERED_RUN: MentionRun = {
		id: "r1",
		note: "n1",
		project: "udl",
		owner_kind: "task",
		owner_key: "26.1",
		model: { kind: "model", runner: null, provider: "fake", host: "local", model: "opus" },
		name: "Opus",
		state: "answered",
		asked_by: "user:alice",
		started_at: "2026-11-24T01:00:00Z",
		answered_at: "2026-11-24T01:01:00Z",
		ended_at: "2026-11-24T01:01:00Z",
		error: "",
		answer_note: "n2",
		tokens_in: 1,
		tokens_out: 2,
		cost_usd: "0.01",
	};

	const ANSWERED_NOTE: Note = {
		id: "n1",
		at: "2026-11-24T01:00:00Z",
		author: "claude",
		note_kind: "review",
		text: "Reviewed.",
		runs: [ANSWERED_RUN],
	};

	it("marks answered mention runs seen once per set of runs", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_mark_answers_seen") return { marked: 1 };
			return {};
		});
		const view = render(
			<Comments
				ctx={fake.ctx}
				notes={[ANSWERED_NOTE]}
				onAdd={async () => {}}
				item="task:udl:26.1"
			/>,
		);
		await waitFor(() => {
			expect(fake.calls.some((one) => one.name === "orch_mark_answers_seen")).toBe(true);
		});
		const call = fake.calls.find((one) => one.name === "orch_mark_answers_seen");
		expect(call?.request).toEqual({ owner_kind: "task", owner: "26.1", project: "udl" });
		view.rerender(
			<Comments
				ctx={fake.ctx}
				notes={[ANSWERED_NOTE]}
				onAdd={async () => {}}
				item="task:udl:26.1"
			/>,
		);
		expect(fake.calls.filter((one) => one.name === "orch_mark_answers_seen")).toHaveLength(1);
		view.rerender(
			<Comments
				ctx={fake.ctx}
				notes={[{ ...ANSWERED_NOTE, runs: [{ ...ANSWERED_RUN, id: "r2" }] }]}
				onAdd={async () => {}}
				item="task:udl:26.1"
			/>,
		);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_mark_answers_seen")).toHaveLength(2);
		});
	});

	it("does not mark answers seen for a malformed item, no answers or a failed call", async () => {
		const failing = fakeCtx((name) => {
			if (name === "orch_mark_answers_seen") throw new Error("gone");
			return {};
		});
		const plain: Note = {
			id: "n1",
			at: "2026-11-24T01:00:00Z",
			author: "claude",
			note_kind: "review",
			text: "Reviewed.",
		};
		render(
			<Comments ctx={failing.ctx} notes={[ANSWERED_NOTE]} onAdd={async () => {}} item="task:udl" />,
		);
		render(<Comments ctx={failing.ctx} notes={[plain]} onAdd={async () => {}} item="task:udl:1" />);
		render(
			<Comments
				ctx={failing.ctx}
				notes={[ANSWERED_NOTE]}
				onAdd={async () => {}}
				item="task:udl:"
			/>,
		);
		render(
			<Comments
				ctx={failing.ctx}
				notes={[ANSWERED_NOTE]}
				onAdd={async () => {}}
				item="task:udl:26.1"
			/>,
		);
		await waitFor(() => {
			expect(failing.calls.some((one) => one.name === "orch_mark_answers_seen")).toBe(true);
		});
	});
});
