import type { JsonValue } from "@udl/ui-sdk";
import { afterEach, describe, expect, it, vi } from "vitest";
import { createStore } from "zustand/vanilla";
import { fakeCtx, settle } from "../testing/fake";
import type { Loaded } from "./inbox";
import {
	cachedModelNames,
	clearKept,
	keptCount,
	keptKeys,
	openKept,
	rememberModelNames,
	setKeptWorkspace,
	warmKept,
	watchShell,
} from "./kept";

/** A little store whose read answers a number from udl, and can be held back. */
function counter(
	fake: ReturnType<typeof fakeCtx>,
	initial = 0,
	start?: { n: number },
): Loaded<{ n: number }> {
	const store = createStore<{ n: number }>(() => start ?? { n: initial });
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
	localStorage.clear();
});

describe("the names kept for @", () => {
	it("stay across a page load in another workspace while the person arrives late", () => {
		rememberModelNames("udl", [{ name: "sonnet" }]);
		setKeptWorkspace("udl");
		const fake = fakeCtx(() => ({}));
		const person = createStore<{ id: string | null }>(() => ({ id: null }));
		Object.assign(fake.ctx.stores, { person });
		watchShell(fake.ctx);
		person.setState({ id: "me" });
		expect(cachedModelNames("udl")).toEqual(["sonnet"]);

		person.setState({ id: null });
		expect(cachedModelNames("udl")).toBeNull();

		rememberModelNames("udl", [{ name: "sonnet" }]);
		person.setState({ id: "me" });
		person.setState({ id: "other" });
		expect(cachedModelNames("udl")).toBeNull();
	});
});

describe("stores kept while the tab is open", () => {
	it("draws what it had at once on a second visit and reads anew behind it", async () => {
		let answer: JsonValue = 1;
		const fake = fakeCtx(() => answer);
		const first = openKept(fake.ctx, "board", { n: 0 }, (start) => counter(fake, 0, start));
		await settle();
		expect(first.store.getState().n).toBe(1);
		first.stop();

		answer = 2;
		const before = fake.calls.length;
		const second = openKept(fake.ctx, "board", { n: 0 }, (start) => counter(fake, 0, start));
		// (At once, before the new read answers.)
		expect(second.store.getState().n).toBe(1);
		await settle();
		expect(fake.calls.length).toBeGreaterThan(before);
		expect(second.store.getState().n).toBe(2);
		second.stop();
	});

	it("starts its inner store from what was kept, so a partial answer keeps the rest", async () => {
		let answer: JsonValue = { n: 1, other: "kept" };
		const fake = fakeCtx(() => answer);
		const partial = (start?: {
			n: number;
			other: string;
		}): Loaded<{ n: number; other: string }> => {
			const store = createStore<{ n: number; other: string }>(() => start ?? { n: 0, other: "" });
			const read = async (): Promise<void> => {
				const got = (await fake.ctx.call("read", {})) as { n: number };
				store.setState((was) => ({ ...was, n: got.n }));
			};
			void read();
			return { store, refresh: read, stop: () => {} };
		};
		const first = openKept(fake.ctx, "board", { n: 0, other: "kept" }, partial);
		await settle();
		first.stop();
		answer = { n: 2 };
		const second = openKept(fake.ctx, "board", { n: 0, other: "" }, partial);
		expect(second.store.getState()).toEqual({ n: 1, other: "kept" });
		await settle();
		expect(second.store.getState()).toEqual({ n: 2, other: "kept" });
		second.stop();
	});

	it("keeps what it had on a network failure, and empties it on a refusal", async () => {
		let fail: Error | null = null;
		const fake = fakeCtx(() => {
			if (fail !== null) {
				throw fail;
			}
			return 1;
		});
		const make = (start?: {
			n: number;
			error?: string | null;
			refused?: boolean;
		}): Loaded<{ n: number; error?: string | null; refused?: boolean }> => {
			const store = createStore<{ n: number; error?: string | null; refused?: boolean }>(
				() => start ?? { n: 0, error: null, refused: false },
			);
			const read = async (): Promise<void> => {
				try {
					const n = (await fake.ctx.call("read", {})) as number;
					store.setState({ n, error: null, refused: false });
				} catch (error) {
					const status = (error as { status?: number }).status;
					const refused = status === 403 || status === 404;
					store.setState((was) => ({
						n: refused ? 0 : was.n,
						error: error instanceof Error ? error.message : String(error),
						refused,
					}));
				}
			};
			void read();
			return { store, refresh: read, stop: () => {} };
		};
		const first = openKept(fake.ctx, "board", { n: 0, error: null, refused: false }, make);
		await settle();
		first.stop();
		fail = new Error("Failed to fetch");
		const second = openKept(fake.ctx, "board", { n: 0, error: null, refused: false }, make);
		await settle();
		expect(second.store.getState().n).toBe(1);
		expect(second.store.getState().error).toContain("Failed to fetch");
		second.stop();
		fail = Object.assign(new Error("any words"), { status: 403 });
		const third = openKept(fake.ctx, "board", { n: 0, error: null, refused: false }, make);
		await settle();
		expect(third.store.getState().n).toBe(0);
		expect(third.store.getState().error).toBe("any words");
		third.stop();
	});

	it("keeps at most twenty stores, forgetting the oldest visit", async () => {
		const fake = fakeCtx(() => 1);
		for (let i = 0; i < 21; i += 1) {
			const opened = openKept(fake.ctx, `page-${i}`, { n: 0 }, (start) => counter(fake, 0, start));
			await settle();
			opened.stop();
		}
		expect(keptCount()).toBe(20);
		expect(keptKeys()).not.toContain("page-0");
		expect(keptKeys()).toContain("page-20");
		// (Opening the evicted one again starts empty, not with old data.)
		const again = openKept(fake.ctx, "page-0", { n: 0 }, (start) => counter(fake, 0, start));
		expect(again.store.getState().n).toBe(0);
		again.stop();
	});

	it("leaves nothing behind on signing out and on a workspace change", async () => {
		const fake = fakeCtx(() => 1);
		const first = openKept(fake.ctx, "board", { n: 0 }, (start) => counter(fake, 0, start));
		await settle();
		first.stop();
		clearKept();
		expect(keptCount()).toBe(0);
		const after = openKept(fake.ctx, "board", { n: 0 }, (start) => counter(fake, 0, start));
		expect(after.store.getState().n).toBe(0);
		after.stop();

		setKeptWorkspace("a");
		const inA = openKept(fake.ctx, "board", { n: 0 }, (start) => counter(fake, 0, start));
		await settle();
		inA.stop();
		setKeptWorkspace("b");
		expect(keptCount()).toBe(0);
	});

	it("warms a page once, and the page takes over the very store the hover opened", async () => {
		const fake = fakeCtx(() => 1);
		const stops: (() => void)[] = [];
		const make = vi.fn((start?: { n: number }) => {
			const inner = counter(fake, 0, start);
			stops.push(inner.stop);
			return inner;
		});
		warmKept(fake.ctx, "board", { n: 0 }, make, 10_000);
		warmKept(fake.ctx, "board", { n: 0 }, make, 10_000);
		expect(make).toHaveBeenCalledTimes(1);
		await settle();
		const opened = openKept(fake.ctx, "board", { n: 0 }, make);
		expect(make).toHaveBeenCalledTimes(1);
		expect(opened.store.getState().n).toBe(1);
		opened.stop();
		expect(stops).toHaveLength(1);
	});

	it("stops a warm store after its hold and keeps what it had for the next open", async () => {
		const fake = fakeCtx(() => 1);
		let stopped = false;
		const make = vi.fn((start?: { n: number }) => {
			const inner = counter(fake, 0, start);
			return {
				...inner,
				stop: () => {
					stopped = true;
					inner.stop();
				},
			};
		});
		warmKept(fake.ctx, "board", { n: 0 }, make, 20);
		await settle();
		expect(stopped).toBe(false);
		await new Promise((done) => setTimeout(done, 40));
		expect(stopped).toBe(true);
		expect(keptCount()).toBe(1);
		const opened = openKept(fake.ctx, "board", { n: 0 }, make);
		expect(make).toHaveBeenCalledTimes(2);
		expect(opened.store.getState().n).toBe(1);
		opened.stop();
	});

	it("clearing while warm stops it and leaves nothing kept", async () => {
		const fake = fakeCtx(() => 1);
		let stopped = false;
		const make = vi.fn((start?: { n: number }) => {
			const inner = counter(fake, 0, start);
			return {
				...inner,
				stop: () => {
					stopped = true;
					inner.stop();
				},
			};
		});
		warmKept(fake.ctx, "board", { n: 0 }, make, 10_000);
		await settle();
		clearKept();
		expect(stopped).toBe(true);
		expect(keptCount()).toBe(0);
	});
});
