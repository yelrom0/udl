import { describe, expect, it } from "vitest";
import { fakeCtx, settle } from "../testing/fake";
import { searchStore } from "./search";

/** What `orch_search` answers: one task, tagged `bug`. */
const FOUND = {
	project: "udl",
	query: "tag:bug",
	tasks: [{ key: "26.1", title: "Projects", feature: "26", state: "open", tags: ["bug"] }],
};

describe("the search store", () => {
	it("asks for what it was made with, and holds what it found", async () => {
		const fake = fakeCtx(() => FOUND);
		const { store, stop } = searchStore(fake.ctx, "tag:bug");

		await settle();
		stop();

		expect(fake.calls.map((one) => [one.name, one.request.query])).toEqual([
			["orch_search", "tag:bug"],
		]);
		expect(store.getState().tasks?.map((one) => one.key)).toEqual(["26.1"]);
		expect(store.getState().error).toBeNull();
	});

	it("holds what asking failed with", async () => {
		const fake = fakeCtx(() => {
			throw new Error("the server said no");
		});
		const { store, stop } = searchStore(fake.ctx, "tag:bug");

		await settle();
		stop();

		expect(store.getState().error).toBe("the server said no");
	});

	it("reads again when a task changes", async () => {
		const fake = fakeCtx(() => FOUND);
		const { store, stop } = searchStore(fake.ctx, "tag:bug");
		await settle();

		fake.emitChange("orch_task", "feature:udl/29");
		await settle();
		stop();

		expect(fake.calls).toHaveLength(2);
		expect(store.getState().tasks).toHaveLength(1);
	});

	it("asks for nothing at all when there is no query", async () => {
		const fake = fakeCtx(() => FOUND);
		const { store, stop } = searchStore(fake.ctx, "   ");

		await settle();
		stop();

		expect(fake.calls).toEqual([]);
		expect(store.getState().tasks).toEqual([]);
	});

	it("stops reading when it is stopped", async () => {
		const fake = fakeCtx(() => FOUND);
		const { stop } = searchStore(fake.ctx, "tag:bug");
		await settle();

		stop();
		fake.emitChange("orch_task", "feature:udl/29");
		await settle();

		expect(fake.calls).toHaveLength(1);
		expect(fake.listeners()).toBe(0);
	});

	it("reads again only for its own project, workspace and wildcards", async () => {
		const fake = fakeCtx(() => FOUND);
		const { stop } = searchStore(fake.ctx, "tag:bug");
		await settle();
		const count = (): number => fake.calls.filter((one) => one.name === "orch_search").length;
		const before = count();

		fake.emitChange("orch_task", "feature:other/1");
		await settle();
		expect(count()).toBe(before);
		fake.emitChange("orch_task", "feature:udl/29", "other");
		await settle();
		expect(count()).toBe(before);
		fake.emitChange("orch_task", "feature:udl/29");
		await settle();
		expect(count()).toBe(before + 1);
		fake.emitChange("orch_task", "feature:udl/29", "*");
		await settle();
		expect(count()).toBe(before + 2);
		fake.emitChange("*", "workspace", "*");
		await settle();
		expect(count()).toBe(before + 3);
		stop();
	});
});
