import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import type { Mentionable } from "../model";
import { Comments, type MentionSource, mentionablesOf } from "./comments";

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

	it("turns a picked model into a chip and sends only what was picked", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="task:4" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "Ask @so", selectionStart: 8 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		expect(screen.getByText("@sonnet")).toBeTruthy();
		fireEvent.change(box, { target: { value: "Ask  please", selectionStart: 11 } });
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "Ask  please",
			mentions: ["sonnet"],
		});
	});

	it("deleting a chip takes the mention away, and undo brings it back", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={[]} onAdd={add} item="task:5" source={sourceOf()} />);
		const box = screen.getByRole("textbox", { name: "Comment" });
		fireEvent.change(box, { target: { value: "@so", selectionStart: 3 } });
		fireEvent.click(await screen.findByRole("button", { name: /sonnet/ }));
		fireEvent.click(screen.getByRole("button", { name: "Remove @sonnet" }));
		expect(screen.queryByText("@sonnet")).toBeNull();
		fireEvent.change(box, { target: { value: "hello", selectionStart: 5 } });
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({ note_kind: "progress", text: "hello" });
		fireEvent.click(screen.getByRole("button", { name: "Undo" }));
		expect(screen.getByText("@sonnet")).toBeTruthy();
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
		fireEvent.change(box, { target: { value: "Ask  please", selectionStart: 11 } });
		fireEvent.click(screen.getAllByRole("button", { name: /^Reply to / })[0]!);
		first.unmount();

		const second = render(
			<Comments notes={NOTES} onAdd={add} item="task:d2" source={sourceOf()} />,
		);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "");
		expect(localStorage.getItem("udl-comments-draft:task:d2")).toBeNull();
		second.unmount();

		render(<Comments notes={NOTES} onAdd={add} item="task:d1" source={sourceOf()} />);
		expect(screen.getByRole("textbox", { name: "Comment" })).toHaveProperty("value", "Ask  please");
		expect(screen.getByText("@sonnet")).toBeTruthy();
		expect(screen.getByText(/Replying to claude/)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "Ask  please",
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
});
