import type { JsonValue } from "@udl/ui-sdk";
import { afterEach, describe, expect, it } from "vitest";
import { createStore } from "zustand/vanilla";
import { fakeCtx, settle } from "../testing/fake";
import type { Loaded } from "./inbox";
import { clearKept, isKeptOld, keptCount, keptKeys, openKept, setKeptWorkspace } from "./kept";

/** A little store whose read answers a number from udl, and can be held back. */
function counter(fake: ReturnType<typeof fakeCtx>, initial = 0): Loaded<{ n: number }> {
	const store = createStore<{ n: number }>(() => ({ n: initial }));
	let stopped = false;
	const read = async (): Promise<void> => {
		const n = (await fake.ctx.call("read", {})) as number;
		if (!stopped) {
			store.setState({ n });
		}
	};
	void read();
	return {
		store,
		refresh: read,
		stop: () => {
			stopped = true;
		},
	};
}

afterEach(() => {
	clearKept();
	setKeptWorkspace("default");
});

describe("stores kept while the tab is open", () => {
	it("draws what it had at once on a second visit and reads anew behind it", async () => {
		let answer: JsonValue = 1;
		const fake = fakeCtx(() => answer);
		const first = openKept(fake.ctx, "board", { n: 0 }, () => counter(fake), ["orch.task.changed"]);
		await settle();
		expect(first.store.getState().n).toBe(1);
		first.stop();

		answer = 2;
		const before = fake.calls.length;
		const second = openKept(fake.ctx, "board", { n: 0 }, () => counter(fake), [
			"orch.task.changed",
		]);
		// (At once, before the new read answers.)
		expect(second.store.getState().n).toBe(1);
		await settle();
		expect(fake.calls.length).toBeGreaterThan(before);
		expect(second.store.getState().n).toBe(2);
		second.stop();
	});

	it("an event while away marks the kept store old and does not read it", async () => {
		const fake = fakeCtx(() => 1);
		const first = openKept(fake.ctx, "board", { n: 0 }, () => counter(fake), ["orch.task.changed"]);
		await settle();
		first.stop();
		const before = fake.calls.length;

		fake.emit("orch.task.changed", { task: "29.2" });
		await settle();
		expect(fake.calls).toHaveLength(before);
		expect(isKeptOld("board")).toBe(true);

		const second = openKept(fake.ctx, "board", { n: 0 }, () => counter(fake), [
			"orch.task.changed",
		]);
		expect(second.store.getState().n).toBe(1);
		await settle();
		expect(isKeptOld("board")).toBe(false);
		second.stop();
	});

	it("keeps at most twenty stores, forgetting the oldest visit", async () => {
		const fake = fakeCtx(() => 1);
		for (let i = 0; i < 21; i += 1) {
			const opened = openKept(fake.ctx, `page-${i}`, { n: 0 }, () => counter(fake), []);
			await settle();
			opened.stop();
		}
		expect(keptCount()).toBe(20);
		expect(keptKeys()).not.toContain("page-0");
		expect(keptKeys()).toContain("page-20");
		// (Opening the evicted one again starts empty, not with old data.)
		const again = openKept(fake.ctx, "page-0", { n: 0 }, () => counter(fake), []);
		expect(again.store.getState().n).toBe(0);
		again.stop();
	});

	it("leaves nothing behind on signing out and on a workspace change", async () => {
		const fake = fakeCtx(() => 1);
		const first = openKept(fake.ctx, "board", { n: 0 }, () => counter(fake), []);
		await settle();
		first.stop();
		clearKept();
		expect(keptCount()).toBe(0);
		const after = openKept(fake.ctx, "board", { n: 0 }, () => counter(fake), []);
		expect(after.store.getState().n).toBe(0);
		after.stop();

		setKeptWorkspace("a");
		const inA = openKept(fake.ctx, "board", { n: 0 }, () => counter(fake), []);
		await settle();
		inA.stop();
		setKeptWorkspace("b");
		expect(keptCount()).toBe(0);
	});
});
