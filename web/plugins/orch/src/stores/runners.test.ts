import type { JsonObject } from "@udl/ui-sdk";
import { describe, expect, it } from "vitest";
import { fakeCtx, settle } from "../testing/fake";
import { chatRunnersStore, runnersStore } from "./runners";

/** What a host answers for the harnesses it has. */
const ANSWER = {
	items: [
		{
			host: "local",
			runner: "opencode",
			health: { installed: true, signed_in: true, version: "1.2.3" },
			models: [{ id: "deepseek-v4.1", name: "DeepSeek V4.1" }],
		},
	],
	problems: [],
};

describe("the harnesses' store (29.6, 25.11)", () => {
	it("asks a host by name when it is given one, as a chat does (29.12)", async () => {
		const asked: unknown[] = [];
		const fake = fakeCtx((name, request) => {
			asked.push({ name, body: request });
			return ANSWER as never;
		});
		const loaded = runnersStore(fake.ctx, "local");
		await settle();

		// (With no host, udl lists the hosts it has records for — and `local` is made only when
		// it is asked for by name, so a chat must name it.)
		expect(asked).toEqual([{ name: "orch_list_runners", body: { host: "local" } }]);
		expect(loaded.store.getState().answered).toBe(true);
	});

	it("reads what every host has, and that it answered", async () => {
		const fake = fakeCtx(() => ANSWER as never);
		const loaded = runnersStore(fake.ctx);
		await settle();

		const state = loaded.store.getState();
		expect(state.items.map((one) => one.runner)).toEqual(["opencode"]);
		expect(state.items[0]?.models.map((one) => one.id)).toEqual(["deepseek-v4.1"]);
		expect(state.answered).toBe(true);
		expect(state.loaded).toBe(true);
		expect(state.error).toBeNull();
	});

	it("says which hosts could not be asked, and that some did", async () => {
		const fake = fakeCtx(
			() => ({ ...ANSWER, problems: ["jeff-wiggle: no route to host"] }) as never,
		);
		const loaded = runnersStore(fake.ctx);
		await settle();

		expect(loaded.store.getState().problems).toEqual(["jeff-wiggle: no route to host"]);
		expect(loaded.store.getState().answered).toBe(true);
	});

	it("takes a name as text when no host answered at all", async () => {
		const fake = fakeCtx(() => {
			throw new Error("no host is up");
		});
		const loaded = runnersStore(fake.ctx);
		await settle();

		const state = loaded.store.getState();
		expect(state.answered).toBe(false);
		expect(state.loaded).toBe(true);
		expect(state.error).toBe("no host is up");
	});

	it("reads again when it is asked to, and says nothing after it stops", async () => {
		let answer: unknown = ANSWER;
		const fake = fakeCtx(() => answer as never);
		const loaded = runnersStore(fake.ctx);
		await settle();

		answer = { items: [], problems: [] };
		await loaded.refresh();
		expect(loaded.store.getState().items).toEqual([]);

		loaded.stop();
		await loaded.refresh();
		expect(loaded.store.getState().items).toEqual([]);

		const failing = fakeCtx(() => {
			throw new Error("no host is up");
		});
		const stopped = runnersStore(failing.ctx);
		await settle();
		stopped.stop();
		await stopped.refresh();
		expect(stopped.store.getState().error).toBe("no host is up");
	});
});

/** One harness on a host, as `orch_list_runners` answers it. */
function listed(host: string, runner: string, over: JsonObject = {}): JsonObject {
	return {
		host,
		runner,
		health: { installed: true, signed_in: true, version: "2.0.0" },
		models: [],
		...over,
	};
}

describe("a chat's harnesses (62.19)", () => {
	it("asks every machine and local, and puts each machine and harness once", async () => {
		const asked: JsonObject[] = [];
		const fake = fakeCtx((_name, request) => {
			asked.push(request);
			if (request.host === "local") {
				return { items: [listed("local", "opencode")], problems: [] };
			}
			return {
				items: [
					listed("local", "opencode"),
					listed("jeff-wiggle", "claude-code"),
					listed("jeff-wiggle", "codex"),
				],
				problems: [],
			};
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		expect(asked).toEqual([{}, { host: "local" }]);
		const state = loaded.store.getState();
		expect(state.items.map((one) => `${one.host}/${one.runner}`)).toEqual([
			"local/opencode",
			"jeff-wiggle/claude-code",
			"jeff-wiggle/codex",
		]);
		expect(state.loaded).toBe(true);
		expect(state.answered).toBe(true);
	});

	it("offers what answered while another machine is slow", async () => {
		let finish: (value: JsonObject) => void = () => {};
		const fake = fakeCtx((_name, request) => {
			if (request.host === "local") {
				return { items: [listed("local", "opencode")], problems: [] };
			}
			return new Promise<JsonObject>((resolve) => {
				finish = resolve;
			});
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		const waiting = loaded.store.getState();
		expect(waiting.items.map((one) => one.runner)).toEqual(["opencode"]);
		expect(waiting.loaded).toBe(false);

		finish({ items: [listed("jeff-wiggle", "claude-code")], problems: [] });
		await settle();
		expect(loaded.store.getState().items.map((one) => one.runner)).toEqual([
			"opencode",
			"claude-code",
		]);
		expect(loaded.store.getState().loaded).toBe(true);
	});

	it("names a machine that could not be asked, and its reason", async () => {
		const fake = fakeCtx((_name, request) => {
			if (request.host === "local") {
				return { items: [listed("local", "opencode")], problems: [] };
			}
			throw new Error("jeff-wiggle: no route to host");
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		const state = loaded.store.getState();
		expect(state.items.map((one) => one.runner)).toEqual(["opencode"]);
		expect(state.problems).toEqual(["jeff-wiggle: no route to host"]);
		expect(state.loaded).toBe(true);
		expect(state.answered).toBe(true);
	});

	it("says every machine answered when nothing is anywhere", async () => {
		const fake = fakeCtx(() => ({ items: [], problems: [] }));
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		const state = loaded.store.getState();
		expect(state.items).toEqual([]);
		expect(state.problems).toEqual([]);
		expect(state.answered).toBe(true);
		expect(state.loaded).toBe(true);
	});

	it("keeps one line when both machines fail the same way", async () => {
		const fake = fakeCtx(() => {
			throw new Error("no host is up");
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		const state = loaded.store.getState();
		expect(state.items).toEqual([]);
		expect(state.problems).toEqual(["no host is up"]);
		expect(state.answered).toBe(false);
		expect(state.loaded).toBe(true);
		expect(state.error).toBe("no host is up");
	});

	it("keeps one line for a problem both reads name", async () => {
		const fake = fakeCtx(() => ({
			items: [listed("local", "opencode")],
			problems: ["jeff-wiggle: no route to host"],
		}));
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		expect(loaded.store.getState().problems).toEqual(["jeff-wiggle: no route to host"]);
	});

	it("reads again, forgets a stale answer, and says nothing after it stops", async () => {
		const pending: {
			host: string | undefined;
			resolve: (value: JsonObject) => void;
			reject: (error: Error) => void;
		}[] = [];
		const fake = fakeCtx((_name, request) => {
			return new Promise<JsonObject>((resolve, reject) => {
				pending.push({ host: request.host as string | undefined, resolve, reject });
			});
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();
		const first = pending.splice(0);
		void loaded.refresh();
		await settle();
		const second = pending.splice(0);
		expect(first.length).toBe(2);
		expect(second.length).toBe(2);

		// (An old read's answer and its failure are both ignored once a new read began.)
		first[0]?.reject(new Error("stale failure"));
		first[1]?.resolve({ items: [listed("old", "codex")], problems: [] });
		second[0]?.resolve({ items: [listed("jeff-wiggle", "claude-code")], problems: [] });
		second[1]?.resolve({ items: [], problems: [] });
		await settle();
		expect(loaded.store.getState().items.map((one) => one.runner)).toEqual(["claude-code"]);
		expect(loaded.store.getState().loaded).toBe(true);

		loaded.stop();
		void loaded.refresh();
		await settle();
		const after = pending.splice(0);
		after[0]?.resolve({ items: [listed("jeff-wiggle", "codex")], problems: [] });
		after[1]?.reject(new Error("too late"));
		await settle();
		expect(loaded.store.getState().items.map((one) => one.runner)).toEqual(["claude-code"]);
	});
});
