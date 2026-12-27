import { describe, expect, it, vi } from "vitest";

import { fakeCtx, settle } from "../testing/fake";
import { coalesced, onChanges, whenLiveBack } from "./once";

/** A read that is finished by hand, and how many times it was started. */
function slow(): { started: number; run: () => Promise<void>; finish: () => void } {
	const hands: (() => void)[] = [];
	const one = {
		started: 0,
		run: async (): Promise<void> => {
			one.started += 1;
			await new Promise<void>((done) => {
				hands.push(done);
			});
		},
		finish: () => {
			for (const done of hands.splice(0)) {
				done();
			}
		},
	};
	return one;
}

describe("one read at a time", () => {
	it("reads once for asks made together, before the read starts", async () => {
		const one = slow();
		const { ask, stop } = coalesced(one.run);

		ask();
		ask();
		ask();
		await settle();

		// (Three asks in the same breath are one read.)
		expect(one.started).toBe(1);
		one.finish();
		await settle();
		expect(one.started).toBe(1);
		stop();
	});

	it("asks once more for asks made while a read is in flight, however many", async () => {
		const one = slow();
		const { ask, stop } = coalesced(one.run, undefined, false, 0);

		ask();
		await settle();
		expect(one.started).toBe(1);

		ask();
		ask();
		one.finish();
		await settle();
		// (Everything asked while it read is one read after it, not three.)
		expect(one.started).toBe(2);

		one.finish();
		await settle();
		expect(one.started).toBe(2);
		stop();
	});

	it("answers every ask it was given, including one it never read", async () => {
		const one = slow();
		const { ask, stop } = coalesced(one.run);

		const first = ask();
		await settle();
		const second = ask();
		stop();
		one.finish();

		await expect(Promise.all([first, second])).resolves.toBeDefined();
		expect(one.started).toBe(1);
	});

	it("starts the next read when one fails, and says what failed", async () => {
		let tries = 0;
		const said: string[] = [];
		const { ask, stop } = coalesced(
			async () => {
				tries += 1;
				if (tries === 1) {
					throw new Error("udl is not answering");
				}
			},
			(error) => {
				said.push(error instanceof Error ? error.message : String(error));
			},
			false,
			0,
		);

		ask();
		await settle();
		ask();
		await settle();

		expect(tries).toBe(2);
		expect(said).toEqual(["udl is not answering"]);
		stop();
	});

	it("starts a further read no sooner than two seconds after the last began", async () => {
		vi.useFakeTimers();
		try {
			let started = 0;
			const { ask, stop } = coalesced(async () => {
				started += 1;
			});
			ask();
			await vi.advanceTimersByTimeAsync(0);
			expect(started).toBe(1);
			ask();
			await vi.advanceTimersByTimeAsync(1999);
			expect(started).toBe(1);
			await vi.advanceTimersByTimeAsync(1);
			expect(started).toBe(2);
			stop();
		} finally {
			vi.useRealTimers();
		}
	});

	it("stops while waiting for its next read, and starts nothing", async () => {
		vi.useFakeTimers();
		try {
			let started = 0;
			const { ask, stop } = coalesced(async () => {
				started += 1;
			});
			ask();
			await vi.advanceTimersByTimeAsync(0);
			ask();
			stop();
			await vi.advanceTimersByTimeAsync(5000);
			expect(started).toBe(1);
		} finally {
			vi.useRealTimers();
		}
	});

	it("asks nothing after it is stopped", async () => {
		const one = slow();
		const { ask, stop } = coalesced(one.run);

		stop();
		ask();
		await settle();

		expect(one.started).toBe(0);
	});

	it("finishes the read it was in, and starts nothing after it", async () => {
		const one = slow();
		const { ask, stop } = coalesced(one.run);

		ask();
		await settle();
		ask();
		stop();
		one.finish();
		await settle();

		expect(one.started).toBe(1);
	});
});

describe("reads on the record kinds a page draws", () => {
	it("waits while the tab is hidden, then reads when it is seen", async () => {
		const original = document.visibilityState;
		Object.defineProperty(document, "visibilityState", {
			value: "hidden",
			configurable: true,
		});
		try {
			let started = 0;
			const { ask, stop } = coalesced(
				async () => {
					started += 1;
				},
				undefined,
				true,
			);
			ask();
			await settle();
			expect(started).toBe(0);
			Object.defineProperty(document, "visibilityState", {
				value: "visible",
				configurable: true,
			});
			document.dispatchEvent(new Event("visibilitychange"));
			await settle();
			expect(started).toBe(1);
			stop();
		} finally {
			Object.defineProperty(document, "visibilityState", {
				value: original,
				configurable: true,
			});
		}
	});

	it("stops a read waiting for a hidden tab to be seen", async () => {
		const original = document.visibilityState;
		Object.defineProperty(document, "visibilityState", {
			value: "hidden",
			configurable: true,
		});
		try {
			let started = 0;
			const { ask, stop } = coalesced(
				async () => {
					started += 1;
				},
				undefined,
				true,
			);
			const pending = ask();
			stop();
			await pending;
			expect(started).toBe(0);
		} finally {
			Object.defineProperty(document, "visibilityState", {
				value: original,
				configurable: true,
			});
		}
	});

	it("hears its kinds in its project and the workspace's own, and a wildcard", () => {
		const fake = fakeCtx(() => ({}));
		let heard = 0;
		const unsubscribe = onChanges(
			fake.ctx,
			["orch_task", "orch_agent"],
			() => "udl",
			() => {
				heard += 1;
			},
		);
		fake.emitChange("orch_task", "feature:udl/29");
		expect(heard).toBe(1);
		fake.emitChange("orch_task", "project:udl");
		expect(heard).toBe(2);
		fake.emitChange("orch_task", "feature:other/1");
		expect(heard).toBe(2);
		fake.emitChange("orch_task", "project:udl", "other");
		expect(heard).toBe(2);
		fake.emitChange("orch_chat", "project:udl");
		expect(heard).toBe(2);
		fake.emitChange("orch_agent", "agent:boss");
		expect(heard).toBe(3);
		fake.emitChange("orch_task", "workspace");
		expect(heard).toBe(4);
		fake.emitChange("*", "workspace", "*");
		expect(heard).toBe(5);
		fake.emitChange("orch_task", "project:udl", "*");
		expect(heard).toBe(6);
		unsubscribe();
		fake.emitChange("orch_task", "feature:udl/29");
		expect(heard).toBe(6);
	});

	it("hears any project when none is known yet", () => {
		const fake = fakeCtx(() => ({}));
		let heard = 0;
		const unsubscribe = onChanges(
			fake.ctx,
			["orch_task"],
			() => "",
			() => {
				heard += 1;
			},
		);
		fake.emitChange("orch_task", "feature:other/1");
		expect(heard).toBe(1);
		fake.emitChange("orch_task", "host:box");
		expect(heard).toBe(2);
		fake.emitChange("orch_task", "account:github:me");
		expect(heard).toBe(3);
		fake.emitChange("orch_task", "ai:local");
		expect(heard).toBe(4);
		fake.emitChange("orch_task", "something:else");
		expect(heard).toBe(5);
		unsubscribe();
	});

	it("asks when the live connection comes back after a break, and not on its first open", () => {
		const fake = fakeCtx(() => ({}));
		let asked = 0;
		const stop = whenLiveBack(fake.ctx, () => {
			asked += 1;
		});
		expect(asked).toBe(0);
		fake.setConnection("offline");
		fake.setConnection("live");
		expect(asked).toBe(1);
		fake.setConnection("offline");
		fake.setConnection("connecting");
		fake.setConnection("live");
		expect(asked).toBe(2);
		fake.setConnection("offline");
		stop();
		fake.setConnection("live");
		expect(asked).toBe(2);
	});

	it("does nothing when there is no live store or its state has no connection", () => {
		const fake = fakeCtx(() => ({}));
		const stop = whenLiveBack({ ...fake.ctx, stores: {} }, () => {
			throw new Error("should not ask");
		});
		stop();
		const listeners: ((state: unknown) => void)[] = [];
		const live = {
			getState: () => ({}),
			subscribe: (listener: (state: unknown) => void) => {
				listeners.push(listener);
				return () => {};
			},
		};
		let asked = 0;
		const stopBad = whenLiveBack({ ...fake.ctx, stores: { live } }, () => {
			asked += 1;
		});
		listeners[0]?.({ connection: 3 });
		listeners[0]?.({ connection: "live" });
		listeners[0]?.({ connection: "offline" });
		listeners[0]?.({ connection: "live" });
		expect(asked).toBe(1);
		stopBad();
	});

	it("stops while a hidden tab is still hidden before it reads", async () => {
		const original = document.visibilityState;
		Object.defineProperty(document, "visibilityState", {
			value: "hidden",
			configurable: true,
		});
		try {
			let started = 0;
			const { ask, stop } = coalesced(
				async () => {
					started += 1;
				},
				undefined,
				true,
			);
			const pending = ask();
			await settle();
			stop();
			await pending;
			expect(started).toBe(0);
		} finally {
			Object.defineProperty(document, "visibilityState", {
				value: original,
				configurable: true,
			});
		}
	});
});
