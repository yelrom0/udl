import type { JsonObject } from "@udl/ui-sdk";
import { describe, expect, it, vi } from "vitest";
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

/** What `list_hosts` answers for these machines. */
function hosts(...names: string[]): JsonObject {
	return { hosts: names.map((name) => ({ name })) };
}

describe("a renewing list", () => {
	const flush = async (): Promise<void> => {
		for (let i = 0; i < 8; i += 1) await Promise.resolve();
	};

	it("asks again after 3 seconds while renewing, and loaded waits for a real answer", async () => {
		vi.useFakeTimers();
		try {
			let asked = 0;
			const fake = fakeCtx((name) => {
				asked += 1;
				if (name === "list_hosts") return hosts("local");
				return { ...ANSWER, renewing: asked < 2 } as never;
			});
			const loaded = runnersStore(fake.ctx, "local");
			await flush();
			expect(loaded.store.getState().renewing).toBe(true);
			expect(loaded.store.getState().loaded).toBe(true);
			const before = fake.calls.length;
			await vi.advanceTimersByTimeAsync(3000);
			await flush();
			expect(fake.calls.length).toBeGreaterThan(before);
			expect(loaded.store.getState().renewing).toBe(false);
			expect(loaded.store.getState().loaded).toBe(true);
			loaded.stop();
		} finally {
			vi.useRealTimers();
		}
	});

	it("a chat's renewing machines are asked again, at most ten times and not after stop", async () => {
		vi.useFakeTimers();
		try {
			let asked = 0;
			const fake = fakeCtx((name) => {
				if (name === "list_hosts") return hosts("local");
				asked += 1;
				return { items: [listed("local", "opencode")], problems: [], renewing: true } as never;
			});
			const loaded = chatRunnersStore(fake.ctx);
			await flush();
			expect(loaded.store.getState().renewing).toBe(true);
			expect(loaded.store.getState().loaded).toBe(true);
			await vi.advanceTimersByTimeAsync(3000 * 12);
			await flush();
			expect(asked).toBe(11);
			loaded.stop();
			await vi.advanceTimersByTimeAsync(3000);
			await flush();
			expect(asked).toBe(11);
		} finally {
			vi.useRealTimers();
		}
	});

	it("loaded is false only while there is nothing to show, and true after ten tries", async () => {
		vi.useFakeTimers();
		try {
			let asked = 0;
			const fake = fakeCtx((name) => {
				if (name === "list_hosts") return hosts("local");
				asked += 1;
				return { items: [], problems: [], renewing: true } as never;
			});
			const loaded = runnersStore(fake.ctx, "local");
			await flush();
			expect(loaded.store.getState().loaded).toBe(false);
			await vi.advanceTimersByTimeAsync(3000 * 11);
			await flush();
			expect(asked).toBe(11);
			expect(loaded.store.getState().loaded).toBe(true);
			loaded.stop();
		} finally {
			vi.useRealTimers();
		}
	});

	it("a row still being read is not an answer: loaded stays false until it is installed or settles", async () => {
		vi.useFakeTimers();
		try {
			const still = listed("local", "opencode", {
				health: { installed: false, signed_in: false, detail: "still being read" },
			});
			const fake = fakeCtx((name) => {
				if (name === "list_hosts") return hosts("local");
				return { items: [still], problems: [], renewing: true } as never;
			});
			const loaded = runnersStore(fake.ctx, "local");
			await flush();
			expect(loaded.store.getState().items).toHaveLength(1);
			expect(loaded.store.getState().loaded).toBe(false);
			loaded.stop();
		} finally {
			vi.useRealTimers();
		}
	});

	it("the fallback without list_hosts keeps the local rows already answered", async () => {
		const release: { done?: () => void } = {};
		const fake = fakeCtx(async (name, request) => {
			if (name === "list_hosts") throw new Error("old udl");
			if (request.host === "local") {
				return { items: [listed("local", "opencode")], problems: [] };
			}
			await new Promise<void>((done) => {
				release.done = done;
			});
			return { items: [listed("other", "codex")], problems: [] };
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();
		expect(loaded.store.getState().items.map((one) => one.host)).toEqual(["local"]);
		release.done?.();
		await settle();
		expect(
			loaded.store
				.getState()
				.items.map((one) => one.host)
				.sort(),
		).toEqual(["local", "other"]);
		loaded.stop();
	});

	it("a renewal keeps each machine's old rows until its new answer, and drops a gone one at the end", async () => {
		let renewal = false;
		const releaseLocal: { done?: () => void } = {};
		const fake = fakeCtx(async (name, request) => {
			if (name === "list_hosts") {
				return hosts("local", "jeff-wiggle", ...(renewal ? [] : ["old"]));
			}
			const host = request.host as string;
			if (renewal && host === "local") {
				await new Promise<void>((done) => {
					releaseLocal.done = done;
				});
			}
			return {
				items: [listed(host, host === "jeff-wiggle" ? "codex" : "opencode")],
				problems: [],
			};
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();
		const names = (): string[] =>
			loaded.store
				.getState()
				.items.map((one) => `${one.host}/${one.runner}`)
				.sort();
		expect(names()).toEqual(["jeff-wiggle/codex", "local/opencode", "old/opencode"]);
		renewal = true;
		const refreshing = loaded.refresh();
		await settle();
		// (The old rows are still there before any new answer arrives.)
		expect(names()).toEqual(["jeff-wiggle/codex", "local/opencode", "old/opencode"]);
		expect(releaseLocal.done).toBeDefined();
		releaseLocal.done?.();
		await refreshing;
		expect(names()).toEqual(["jeff-wiggle/codex", "local/opencode"]);
		loaded.stop();
	});
});

describe("a chat's harnesses (62.19)", () => {
	it("reads the machines first, then asks each once at the same time", async () => {
		const asked: { name: string; request: JsonObject }[] = [];
		const fake = fakeCtx((name, request) => {
			asked.push({ name, request });
			if (name === "list_hosts") {
				return hosts("local", "jeff-wiggle");
			}
			return {
				items: [listed(request.host as string, request.host === "local" ? "opencode" : "codex")],
				problems: [],
			};
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		expect(asked).toEqual([
			{ name: "list_hosts", request: {} },
			{ name: "orch_list_runners", request: { host: "local" } },
			{ name: "orch_list_runners", request: { host: "jeff-wiggle" } },
		]);
		const state = loaded.store.getState();
		expect(state.items.map((one) => `${one.host}/${one.runner}`)).toEqual([
			"local/opencode",
			"jeff-wiggle/codex",
		]);
		expect(state.loaded).toBe(true);
		expect(state.answered).toBe(true);
	});

	it("asks local too when the list does not have it", async () => {
		const asked: JsonObject[] = [];
		const fake = fakeCtx((name, request) => {
			if (name === "list_hosts") {
				return hosts("jeff-wiggle");
			}
			asked.push(request);
			return { items: [listed(request.host as string, "codex")], problems: [] };
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		expect(asked).toEqual([{ host: "jeff-wiggle" }, { host: "local" }]);
		expect(loaded.store.getState().items.map((one) => one.host)).toEqual(["jeff-wiggle", "local"]);
	});

	it("offers what answered while another machine is slow", async () => {
		let finish: (value: JsonObject) => void = () => {};
		const fake = fakeCtx((name, request) => {
			if (name === "list_hosts") {
				return hosts("local", "jeff-wiggle");
			}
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
		expect(waiting.loaded).toBe(true);

		finish({ items: [listed("jeff-wiggle", "claude-code")], problems: [] });
		await settle();
		expect(loaded.store.getState().items.map((one) => one.runner)).toEqual([
			"opencode",
			"claude-code",
		]);
		expect(loaded.store.getState().loaded).toBe(true);
	});

	it("names a machine that could not be asked, and its reason", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "list_hosts") {
				return hosts("local", "jeff-wiggle");
			}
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
		const fake = fakeCtx((name) => {
			if (name === "list_hosts") {
				return hosts("local");
			}
			return { items: [], problems: [] };
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		const state = loaded.store.getState();
		expect(state.items).toEqual([]);
		expect(state.problems).toEqual([]);
		expect(state.answered).toBe(true);
		expect(state.loaded).toBe(true);
	});

	it("reads without a host when list_hosts fails, and local too", async () => {
		const asked: { name: string; request: JsonObject }[] = [];
		const fake = fakeCtx((name, request) => {
			asked.push({ name, request });
			if (name === "list_hosts") {
				throw new Error("list_hosts is not there");
			}
			const host = typeof request.host === "string" ? request.host : "local";
			return { items: [listed(host, "opencode")], problems: [] };
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		expect(asked).toEqual([
			{ name: "list_hosts", request: {} },
			{ name: "orch_list_runners", request: {} },
			{ name: "orch_list_runners", request: { host: "local" } },
		]);
		expect(loaded.store.getState().items).toEqual([
			expect.objectContaining({ host: "local", runner: "opencode" }),
		]);
		expect(loaded.store.getState().loaded).toBe(true);
	});

	it("reads without a host when list_hosts gives no hosts", async () => {
		const asked: string[] = [];
		const fake = fakeCtx((name, request) => {
			asked.push(`${name}:${String(request.host ?? "")}`);
			if (name === "list_hosts") {
				return { items: [] };
			}
			return { items: [], problems: [] };
		});
		chatRunnersStore(fake.ctx);
		await settle();

		expect(asked).toEqual(["list_hosts:", "orch_list_runners:", "orch_list_runners:local"]);
	});

	it("keeps one line when every read fails the same way", async () => {
		const fake = fakeCtx((name) => {
			if (name === "list_hosts") {
				throw new Error("no host is up");
			}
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
		const fake = fakeCtx((name) => {
			if (name === "list_hosts") {
				return hosts("local", "jeff-wiggle");
			}
			return {
				items: [listed("local", "opencode")],
				problems: ["jeff-wiggle: no route to host"],
			};
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();

		expect(loaded.store.getState().problems).toEqual(["jeff-wiggle: no route to host"]);
	});

	it("reads again, forgets a stale answer, and says nothing after it stops", async () => {
		const pending: {
			name: string;
			host: string | undefined;
			resolve: (value: JsonObject) => void;
			reject: (error: Error) => void;
		}[] = [];
		const fake = fakeCtx((name, request) => {
			return new Promise<JsonObject>((resolve, reject) => {
				pending.push({
					name,
					host: request.host as string | undefined,
					resolve,
					reject,
				});
			});
		});
		const loaded = chatRunnersStore(fake.ctx);
		await settle();
		const firstList = pending.splice(0);
		expect(firstList.map((one) => one.name)).toEqual(["list_hosts"]);
		firstList[0]?.resolve(hosts("local"));
		await settle();
		const firstAsks = pending.splice(0);
		expect(firstAsks.map((one) => one.host)).toEqual(["local"]);

		void loaded.refresh();
		await settle();
		const secondList = pending.splice(0);
		expect(secondList.map((one) => one.name)).toEqual(["list_hosts"]);
		secondList[0]?.resolve(hosts("local", "jeff-wiggle"));
		await settle();
		const secondAsks = pending.splice(0);
		expect(secondAsks.map((one) => one.host)).toEqual(["local", "jeff-wiggle"]);

		// (An old read's answer and its failure are both ignored once a new read began.)
		firstAsks[0]?.reject(new Error("stale failure"));
		secondAsks[0]?.resolve({ items: [listed("local", "opencode")], problems: [] });
		secondAsks[1]?.resolve({ items: [listed("jeff-wiggle", "claude-code")], problems: [] });
		await settle();
		expect(loaded.store.getState().items.map((one) => one.runner)).toEqual([
			"opencode",
			"claude-code",
		]);
		expect(loaded.store.getState().loaded).toBe(true);

		loaded.stop();
		void loaded.refresh();
		await settle();
		const afterList = pending.splice(0);
		expect(afterList.map((one) => one.name)).toEqual(["list_hosts"]);
		afterList[0]?.resolve(hosts("jeff-wiggle"));
		await settle();
		expect(pending).toEqual([]);
		expect(loaded.store.getState().items.map((one) => one.runner)).toEqual([
			"opencode",
			"claude-code",
		]);
	});
});
