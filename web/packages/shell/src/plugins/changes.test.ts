/**
 * ----------------
 * - changes.test.ts -
 * ----------------
 *
 * The page's one change source: notices reach only the listeners that asked for their kinds,
 * a reload reaches all of them, and a malformed notice reaches none.
 */

import type { ChangeNotice } from "@udl/ui-sdk";
import { afterEach, describe, expect, it } from "vitest";
import { changesOf, forgetChangeListeners, publishChange, publishChangeReload } from "./changes";

afterEach(() => {
	forgetChangeListeners();
});

describe("the page's change source", () => {
	it("hands a notice to listeners of its kind, and to a wildcard listener", () => {
		const changes = changesOf();
		const tasks: ChangeNotice[] = [];
		const any: ChangeNotice[] = [];
		const stopTasks = changes(["orch_task"], (change) => tasks.push(change));
		const stopAny = changes(["*"], (change) => any.push(change));

		publishChange({ workspace: "alpha", kind: "orch_task", resource: "feature:p/1" });
		publishChange({ workspace: "alpha", kind: "orch_chat", resource: "project:p" });

		expect(tasks).toEqual([{ workspace: "alpha", kind: "orch_task", resource: "feature:p/1" }]);
		expect(any).toHaveLength(2);
		stopTasks();
		stopAny();
		publishChange({ workspace: "alpha", kind: "orch_task", resource: "feature:p/1" });
		expect(tasks).toHaveLength(1);
	});

	it("tells every listener to read again on a reload", () => {
		const changes = changesOf();
		const heard: ChangeNotice[] = [];
		const stop = changes(["orch_task"], (change) => heard.push(change));

		publishChangeReload();

		expect(heard).toEqual([{ workspace: "*", kind: "*", resource: "*" }]);
		stop();
	});

	it("ignores a notice that is not a change, and keeps going when a listener throws", () => {
		const changes = changesOf();
		const heard: ChangeNotice[] = [];
		changes(["orch_task"], () => {
			throw new Error("one plugin's listener broke");
		});
		const stop = changes(["orch_task"], (change) => heard.push(change));

		for (const bad of [null, "text", 7, {}, { kind: 1 }, { workspace: "w", kind: "orch_task" }]) {
			expect(() => publishChange(bad)).not.toThrow();
		}
		expect(() =>
			publishChange({ workspace: "w", kind: "orch_task", resource: "project:p" }),
		).not.toThrow();
		expect(heard).toEqual([{ workspace: "w", kind: "orch_task", resource: "project:p" }]);
		stop();
	});

	it("keeps going when one listener throws on a reload", () => {
		const changes = changesOf();
		const heard: ChangeNotice[] = [];
		changes(["orch_task"], () => {
			throw new Error("one plugin's listener broke");
		});
		const stop = changes(["orch_task"], (change) => heard.push(change));

		expect(() => publishChangeReload()).not.toThrow();
		expect(heard).toHaveLength(1);
		stop();
	});
});


describe("a workspace reload hint", () => {
	it("reaches listeners of every kind", () => {
		const changes = changesOf();
		const tasks: ChangeNotice[] = [];
		const stop = changes(["orch_task"], (change) => tasks.push(change));

		publishChange({ workspace: "alpha", kind: "*", resource: "*" });

		expect(tasks).toEqual([{ workspace: "alpha", kind: "*", resource: "*" }]);
		stop();
	});
});
