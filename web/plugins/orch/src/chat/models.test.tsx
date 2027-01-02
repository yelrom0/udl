import { act, fireEvent, render, screen, within } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import type { ChatModelGroup } from "../model";
import { type ChatModelsState, type ChatPick, keepPick } from "../stores/chatModels";
import { ModelPicker } from "./models";

const choice = (model: string, over: Partial<ChatModelGroup["choices"][number]> = {}) => ({
	name: model,
	model,
	providers: [] as string[],
	costs_money: false as boolean | null,
	...over,
});

const group = (over: Partial<ChatModelGroup>): ChatModelGroup => ({
	kind: "subscription",
	title: "Claude Code",
	runner: "claude-code",
	host: "jeff-wiggle",
	plan: "Max",
	ready: true,
	sign_in: false,
	problem: "",
	choices: [choice("", { name: "Claude Code's own choice" }), choice("opus", { name: "Opus" })],
	...over,
});

const CODEX = group({
	title: "Codex",
	runner: "codex",
	plan: "",
	ready: false,
	sign_in: true,
	problem: "You aren't signed in to Codex on jeff-wiggle.",
	choices: [],
});

const ROUTER = group({
	kind: "service",
	title: "OpenRouter",
	runner: "",
	host: "",
	plan: "",
	choices: [
		choice("moonshot/kimi", { providers: ["router-a", "router-b"], costs_money: true }),
		choice("nvidia/nemotron:free", { providers: ["router-a"] }),
	],
});

const KIMI: ChatPick = { runner: "", host: "", provider: "router-a", model: "moonshot/kimi" };
const OPUS: ChatPick = {
	runner: "claude-code",
	host: "jeff-wiggle",
	provider: "",
	model: "opus",
};

function picker(over: Partial<ChatModelsState> = {}, value: ChatPick | null = null) {
	const onPick = vi.fn();
	const refresh = vi.fn(async () => {});
	const state = {
		groups: [group({}), CODEX, ROUTER],
		problems: [],
		loaded: true,
		error: null,
		refresh,
		...over,
	};
	const view = render(
		<div>
			<ModelPicker onPick={onPick} state={state} value={value} />
			<button type="button">Elsewhere</button>
		</div>,
	);
	const button = () => screen.getByRole("button", { name: /^Model/ });
	const open = () => fireEvent.click(button());
	const box = () => screen.getByRole("combobox", { name: "Search the models" });
	const names = () =>
		screen.queryAllByRole("option").map((one) => one.firstElementChild?.textContent);
	return { onPick, refresh, button, open, box, names, view };
}

beforeEach(() => {
	localStorage.clear();
});

describe("the model picker (45.66)", () => {
	it("says what is chosen, what it is with, and where", () => {
		const { button } = picker({}, OPUS);

		expect(button().textContent).toContain("Claude Code · Opus");
		expect(button().textContent).toContain("Max · jeff-wiggle");
		expect(screen.queryByRole("listbox")).toBeNull();
	});

	it("says that a model of a service costs money", () => {
		const { button } = picker({}, KIMI);

		expect(button().textContent).toContain("moonshot/kimi");
		expect(button().textContent).toContain("OpenRouter · costs per use");
	});

	it.each([
		[{ loaded: false, groups: [] }, null, "Looking for models…"],
		[{}, null, "Choose a model"],
		[{}, { ...KIMI, model: "gone/model" }, "gone/model"],
		[{}, { ...OPUS, model: "", runner: "pi", host: "local" }, "pi"],
	])("says so when there is nothing to say: %#", (over, value, said) => {
		const { button } = picker(over, value);

		expect(button().textContent).toContain(said);
	});

	it("has subscriptions first, then the services, then other programs", () => {
		const { open } = picker({
			groups: [
				group({}),
				ROUTER,
				group({
					kind: "program",
					title: "OpenCode",
					runner: "opencode",
					host: "local",
					plan: "",
					choices: [choice("", { name: "OpenCode's own choice", costs_money: null })],
				}),
			],
		});
		open();

		const groups = screen.getAllByRole("group");
		expect(groups.map((one) => one.getAttribute("aria-label"))).toEqual([
			"With your subscription",
			"OpenRouter",
			"Other programs",
		]);
		expect(within(groups[1] as HTMLElement).getAllByRole("option")[1]?.textContent).toContain(
			"free",
		);
		expect(groups[2]?.textContent).toContain("udl's own machine");
	});

	it("says what costs money, and nothing when udl can't tell", () => {
		const { open } = picker({
			groups: [
				group({ plan: "API key", choices: [choice("opus", { costs_money: true })] }),
				{ ...ROUTER, choices: [choice("own/model", { providers: ["x"], costs_money: null })] },
			],
		});
		open();

		const [keyed, unknown] = screen.getAllByRole("option");
		expect(keyed?.textContent).toContain("API key · jeff-wiggle · costs per use");
		expect(unknown?.textContent).toBe("own/model");
	});

	it("finds a model by words in any order, and takes it with Enter", () => {
		const { open, box, names, onPick, button } = picker();
		open();
		expect(document.activeElement).toBe(box());
		fireEvent.change(box(), { target: { value: "kimi openrouter" } });

		expect(names()).toEqual(["moonshot/kimi"]);
		fireEvent.keyDown(box(), { key: "Enter" });

		expect(onPick).toHaveBeenCalledWith(KIMI);
		expect(screen.queryByRole("listbox")).toBeNull();
		expect(document.activeElement).toBe(button());
	});

	it("goes through the rows with the arrows, and stays on the list", () => {
		const { open, box, onPick } = picker();
		open();
		const on = () =>
			document.getElementById(box().getAttribute("aria-activedescendant") ?? "")?.textContent;

		fireEvent.keyDown(box(), { key: "ArrowUp" });
		expect(on()).toContain("own choice");
		fireEvent.keyDown(box(), { key: "ArrowDown" });
		expect(on()).toContain("Opus");
		for (let step = 0; step < 9; step += 1) fireEvent.keyDown(box(), { key: "ArrowDown" });
		expect(on()).toContain("nemotron");
		fireEvent.keyDown(box(), { key: "x" });
		fireEvent.keyDown(box(), { key: "Enter" });

		expect(onPick).toHaveBeenCalledWith({
			...KIMI,
			model: "nvidia/nemotron:free",
		});
	});

	it("takes a row that is clicked", () => {
		const { open, onPick } = picker({}, OPUS);
		open();
		expect(screen.getByRole("option", { selected: true }).textContent).toContain("Opus");
		fireEvent.click(screen.getByText("moonshot/kimi"));

		expect(onPick).toHaveBeenCalledWith(KIMI);
	});

	it("has what was used last at the top, and once while searching", () => {
		keepPick({ ...KIMI, provider: "router-b" });
		keepPick({ ...KIMI, model: "gone/model" });
		const { open, box, names, onPick } = picker();
		open();

		expect(screen.getAllByRole("group")[0]?.getAttribute("aria-label")).toBe("Used last");
		expect(names()[0]).toBe("moonshot/kimi");
		fireEvent.change(box(), { target: { value: "kimi" } });
		expect(names()).toEqual(["moonshot/kimi"]);
		fireEvent.change(box(), { target: { value: "" } });
		fireEvent.keyDown(box(), { key: "Enter" });

		// (The way it went then, not the first one.)
		expect(onPick).toHaveBeenCalledWith({ ...KIMI, provider: "router-b" });
	});

	it("lets a person choose the connection when there is more than one", () => {
		const { onPick } = picker({}, KIMI);
		fireEvent.change(screen.getByLabelText("Through"), { target: { value: "router-b" } });

		expect(onPick).toHaveBeenCalledWith({ ...KIMI, provider: "router-b" });
	});

	it("says who isn't signed in, and where to do it", () => {
		const { open, names } = picker();
		open();

		expect(screen.getByText("You aren't signed in to Codex on jeff-wiggle.")).toBeTruthy();
		expect(screen.getByRole("link", { name: "Sign in to Codex" }).getAttribute("href")).toContain(
			"/ui/p/orch/",
		);
		expect(names().join()).not.toContain("Codex");
	});

	it("names a program that waits for something else, without a sign-in", () => {
		const { open } = picker({
			groups: [{ ...CODEX, sign_in: false, problem: "jeff-wiggle can't reach udl." }],
		});
		open();

		expect(screen.getByText("jeff-wiggle can't reach udl.")).toBeTruthy();
		expect(screen.queryByRole("link")).toBeNull();
		expect(screen.getByText("There is nothing to choose yet.")).toBeTruthy();
	});

	it("names a machine that did not answer, and asks again", async () => {
		const { open, refresh } = picker({
			problems: ["old-laptop didn't answer within 5 seconds"],
			error: "udl is away",
		});
		open();

		expect(screen.getByText("old-laptop didn't answer within 5 seconds")).toBeTruthy();
		expect(screen.getByRole("alert").textContent).toBe("udl is away");
		await act(async () => {
			fireEvent.click(screen.getByRole("button", { name: "Look again" }));
		});
		expect(refresh).toHaveBeenCalledOnce();
	});

	it("draws the first fifty of a long list, and says how many there are more", () => {
		const many = Array.from({ length: 62 }, (_, at) =>
			choice(`maker/model-${at}`, { providers: ["router-a"] }),
		);
		const { open, box, names } = picker({ groups: [{ ...ROUTER, choices: many }] });
		open();

		expect(names()).toHaveLength(50);
		expect(screen.getByText("12 more: search for the one you want.")).toBeTruthy();
		fireEvent.change(box(), { target: { value: "model-61" } });
		expect(names()).toEqual(["maker/model-61"]);
		fireEvent.change(box(), { target: { value: "nothing like it" } });
		expect(screen.getByText("Nothing has those words.")).toBeTruthy();
		fireEvent.keyDown(box(), { key: "Enter" });
		expect(screen.getByRole("listbox")).toBeTruthy();
	});

	it("says that it is still asking", () => {
		const { open } = picker({ groups: [], loaded: false });
		open();

		expect(screen.getByText("Asking your machines and services…")).toBeTruthy();
	});

	it("closes with Escape, with its button, and when the focus goes elsewhere", () => {
		const { open, box, button } = picker();
		open();
		fireEvent.keyDown(box(), { key: "Escape" });
		expect(screen.queryByRole("listbox")).toBeNull();
		open();
		fireEvent.click(button());
		expect(screen.queryByRole("listbox")).toBeNull();
		open();
		fireEvent.blur(box(), { relatedTarget: button() });
		expect(screen.getByRole("listbox")).toBeTruthy();
		fireEvent.blur(box(), { relatedTarget: screen.getByText("Elsewhere") });
		expect(screen.queryByRole("listbox")).toBeNull();
	});
});
