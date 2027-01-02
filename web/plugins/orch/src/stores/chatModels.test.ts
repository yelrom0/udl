import { beforeEach, describe, expect, it } from "vitest";
import { chatModelsOf } from "../model";
import { fakeCtx } from "../testing/fake";
import {
	CHAT_MODELS_USED,
	type ChatPick,
	chatModelsStore,
	firstPick,
	keepPick,
	samePick,
	usedPicks,
} from "./chatModels";

const ANSWER = {
	groups: [
		{
			kind: "subscription",
			title: "Claude Code",
			runner: "claude-code",
			host: "jeff-wiggle",
			plan: "Max",
			ready: true,
			sign_in: false,
			problem: "",
			choices: [
				{ name: "Claude Code's own choice", model: "", providers: [], costs_money: false },
				{ name: "Claude Opus", model: "opus", providers: [], costs_money: false },
			],
		},
		{
			kind: "subscription",
			title: "Codex",
			runner: "codex",
			host: "jeff-wiggle",
			plan: null,
			ready: false,
			sign_in: true,
			problem: "You aren't signed in to Codex on jeff-wiggle.",
			choices: [],
		},
		{
			kind: "service",
			title: "OpenRouter",
			runner: null,
			host: null,
			plan: null,
			ready: true,
			sign_in: false,
			problem: "",
			choices: [
				{
					name: "moonshot/kimi",
					model: "moonshot/kimi",
					providers: ["router-a", "router-b"],
					costs_money: true,
				},
			],
		},
	],
	problems: ["old-laptop didn't answer within 5 seconds"],
};

const claude: ChatPick = { runner: "claude-code", host: "jeff-wiggle", provider: "", model: "" };
const kimi: ChatPick = { runner: "", host: "", provider: "router-b", model: "moonshot/kimi" };

beforeEach(() => {
	localStorage.clear();
});

describe("what a chat can be started with (45.66)", () => {
	it("reads the groups and the problems", () => {
		const { groups, problems } = chatModelsOf(ANSWER);

		expect(groups.map((one) => [one.kind, one.title, one.host])).toEqual([
			["subscription", "Claude Code", "jeff-wiggle"],
			["subscription", "Codex", "jeff-wiggle"],
			["service", "OpenRouter", ""],
		]);
		expect(groups[2]?.choices[0]?.providers).toEqual(["router-a", "router-b"]);
		expect(problems).toEqual(["old-laptop didn't answer within 5 seconds"]);
	});

	it("reads nothing out of an answer that isn't one", () => {
		expect(chatModelsOf(null)).toEqual({ groups: [], problems: [] });
	});

	it("asks once, and again when it is refreshed", async () => {
		const fake = fakeCtx(() => ANSWER);
		const { store, refresh, stop } = chatModelsStore(fake.ctx);
		await new Promise((resolve) => setTimeout(resolve));

		expect(store.getState().groups).toHaveLength(3);
		expect(store.getState().loaded).toBe(true);
		await refresh();
		stop();

		expect(fake.calls.map((one) => [one.name, one.request])).toEqual([
			["orch_list_chat_models", {}],
			["orch_list_chat_models", { again: true }],
		]);
	});

	it("keeps what it had when asking again fails, and says so", async () => {
		let fails = false;
		const fake = fakeCtx(() => {
			if (fails) throw new Error("udl is away");
			return ANSWER;
		});
		const { store, refresh } = chatModelsStore(fake.ctx);
		await new Promise((resolve) => setTimeout(resolve));
		fails = true;
		await refresh();

		expect(store.getState().groups).toHaveLength(3);
		expect(store.getState().error).toBe("udl is away");
	});

	it("says nothing of a failure after its page went away", async () => {
		const fake = fakeCtx(() => Promise.reject(new Error("udl is away")));
		const { store, stop } = chatModelsStore(fake.ctx);
		stop();
		await new Promise((resolve) => setTimeout(resolve));

		expect(store.getState().error).toBeNull();
	});

	it("takes nothing after its page went away", async () => {
		const fake = fakeCtx(() => ANSWER);
		const { store, stop } = chatModelsStore(fake.ctx);
		stop();
		await new Promise((resolve) => setTimeout(resolve));

		expect(store.getState().loaded).toBe(false);
	});
});

describe("the choice a chat begins with", () => {
	const { groups } = chatModelsOf(ANSWER);

	it("is the subscription that is signed in, when nothing was used before", () => {
		expect(firstPick(groups, [])).toEqual(claude);
	});

	it("is the one used last that is still there", () => {
		const gone: ChatPick = { ...kimi, model: "moonshot/gone" };

		expect(firstPick(groups, [gone, kimi, claude])).toEqual(kimi);
	});

	it("is never a model that costs money, or a program nobody is signed in to", () => {
		expect(firstPick(groups.slice(1), [])).toBeNull();
	});
});

describe("the last ones used", () => {
	it("are kept in this browser, the newest first, five of them and each once", () => {
		const models = ["a", "b", "c", "d", "e", "f", "c"];
		for (const model of models) {
			keepPick({ ...kimi, model });
		}

		expect(usedPicks().map((one) => one.model)).toEqual(["c", "f", "e", "d", "b"]);
	});

	it("are none when the browser kept something else", () => {
		localStorage.setItem(CHAT_MODELS_USED, "{not json");
		expect(usedPicks()).toEqual([]);
		localStorage.setItem(CHAT_MODELS_USED, '{"model": "a"}');
		expect(usedPicks()).toEqual([]);
	});

	it("are the same by where they run, and what", () => {
		expect(samePick(claude, { ...claude })).toBe(true);
		expect(samePick(claude, { ...claude, host: "local" })).toBe(false);
		expect(samePick(claude, null)).toBe(false);
	});
});
