import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Comments } from "./comments";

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

describe("<Comments>", () => {
	it("draws threads one level deep", () => {
		render(<Comments notes={NOTES} />);
		const list = screen.getByRole("list", { name: "Comments" });
		expect(list.textContent).toContain("Reviewed.");
		expect(list.textContent).toContain("A reply.");
	});

	it("sends a reply", async () => {
		const add = vi.fn(async () => {});
		render(<Comments notes={NOTES} onAdd={add} />);
		fireEvent.click(screen.getAllByRole("button", { name: "Reply" })[0]!);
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

	it("offers models on @ and turns a pick into a chip", async () => {
		const add = vi.fn(async () => {});
		const source = vi.fn(async () => [
			{
				name: "sonnet",
				kind: "model",
				runner: "claude-code",
				host: "local",
				model: "sonnet",
				costs_money: false,
			},
		]);
		render(<Comments notes={[]} onAdd={add} source={source} item="task:2" />);
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "@so" },
		});
		expect(await screen.findByRole("button", { name: /sonnet/ })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: /sonnet/ }));
		expect(screen.getByText("@sonnet")).toBeTruthy();
		fireEvent.change(screen.getByRole("textbox", { name: "Comment" }), {
			target: { value: "hello" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
		expect(add).toHaveBeenCalledWith({
			note_kind: "progress",
			text: "hello",
			mentions: ["sonnet"],
		});
		fireEvent.click(screen.getByRole("button", { name: "Remove @sonnet" }));
		expect(screen.queryByText("@sonnet")).toBeNull();
	});
});
