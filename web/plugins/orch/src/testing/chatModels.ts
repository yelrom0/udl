import type { JsonObject } from "@udl/ui-sdk";

/** What udl answers a chat can be started with (45.66). */
export const CHAT_MODELS: JsonObject = {
	groups: [
		{
			kind: "subscription",
			title: "Claude Code",
			runner: "claude-code",
			host: "local",
			plan: "Max",
			ready: true,
			choices: [
				{ name: "Claude Code's own choice", model: "", providers: [], costs_money: false },
				{ name: "Sonnet", model: "claude-sonnet", providers: [], costs_money: false },
			],
		},
		{
			kind: "service",
			title: "OpenAI",
			ready: true,
			choices: [{ name: "gpt-5", model: "gpt-5", providers: ["openai"], costs_money: true }],
		},
	],
	problems: [],
};
