import { beforeEach, describe, expect, it } from "vitest";
import { fold, foldedOf, subscribeFold, toggleFold, unfold } from "./folds";

describe("what a reader folded", () => {
	beforeEach(() => {
		localStorage.clear();
	});

	it("starts with nothing folded", () => {
		expect(foldedOf("feature/29")).toEqual(new Set());
	});

	it("remembers a fold in the browser's own store, so a reload keeps it", () => {
		fold("feature/29", "notes");
		expect(foldedOf("feature/29")).toEqual(new Set(["notes"]));
		expect(localStorage.getItem("udl.orch.folded")).toBe('{"feature/29":["notes"]}');
	});

	it("unfolds, and keeps a page's folds apart from another's", () => {
		fold("feature/29", "notes");
		fold("feature/29", "links");
		fold("feature/30", "tasks");
		unfold("feature/29", "notes");
		expect(foldedOf("feature/29")).toEqual(new Set(["links"]));
		expect(foldedOf("feature/30")).toEqual(new Set(["tasks"]));
	});

	it("says what a fold now is, and tells whoever listens", () => {
		let told = 0;
		const stop = subscribeFold(() => {
			told += 1;
		});
		expect(toggleFold("feature/29", "notes")).toBe(true);
		expect(toggleFold("feature/29", "notes")).toBe(false);
		stop();
		expect(told).toBe(2);
		expect(foldedOf("feature/29")).toEqual(new Set());
	});

	it("reads nothing from a store it cannot parse, rather than failing", () => {
		localStorage.setItem("udl.orch.folded", "{not json");
		expect(foldedOf("feature/29")).toEqual(new Set());
		fold("feature/29", "notes");
		expect(foldedOf("feature/29")).toEqual(new Set(["notes"]));
	});

	it("ignores a store that holds a list, nothing, or a page that is not a list of names", () => {
		for (const bad of ["null", "[]", "7", '"text"']) {
			localStorage.setItem("udl.orch.folded", bad);
			expect(foldedOf("feature/29")).toEqual(new Set());
		}
		localStorage.setItem(
			"udl.orch.folded",
			JSON.stringify({ "feature/29": "notes", "feature/30": [7, "a"] }),
		);
		expect(foldedOf("feature/29")).toEqual(new Set());
		expect(foldedOf("feature/30")).toEqual(new Set(["a"]));
	});

	it("does nothing when folding what is folded or unfolding what is not", () => {
		let told = 0;
		const stop = subscribeFold(() => {
			told += 1;
		});
		fold("feature/29", "notes");
		fold("feature/29", "notes");
		unfold("feature/29", "missing");
		stop();
		expect(told).toBe(1);
		expect(foldedOf("feature/29")).toEqual(new Set(["notes"]));
	});

	it("unfolds a fold it could not write, when the store reads but refuses to write", () => {
		// (A full disk: reads work, writes throw. A fold the store already holds must still be
		// unfoldable, and the page's own copy must win over the store's — both ways.)
		const page = "feature/disk-full";
		localStorage.setItem("udl.orch.folded", JSON.stringify({ [page]: ["notes"] }));
		const real = window.localStorage;
		const refusing: Storage = {
			clear: () => {
				real.clear();
			},
			getItem: (key: string) => real.getItem(key),
			key: (index: number) => real.key(index),
			get length() {
				return real.length;
			},
			removeItem: (key: string) => {
				real.removeItem(key);
			},
			setItem: () => {
				throw new Error("refused");
			},
		};
		const original = Object.getOwnPropertyDescriptor(window, "localStorage");
		Object.defineProperty(window, "localStorage", { configurable: true, value: refusing });
		try {
			expect(foldedOf(page)).toEqual(new Set(["notes"]));
			// (Unfolded, though the store still says otherwise…)
			expect(toggleFold(page, "notes")).toBe(false);
			expect(foldedOf(page)).toEqual(new Set());
			// (…and folded again.)
			expect(toggleFold(page, "notes")).toBe(true);
			expect(foldedOf(page)).toEqual(new Set(["notes"]));
		} finally {
			if (original !== undefined) {
				Object.defineProperty(window, "localStorage", original);
			}
		}
	});

	it("keeps a fold in memory when the store refuses, so the button still works", () => {
		const refusing = {
			...localStorage,
			getItem: () => {
				throw new Error("refused");
			},
			setItem: () => {
				throw new Error("refused");
			},
		};
		const original = Object.getOwnPropertyDescriptor(window, "localStorage");
		Object.defineProperty(window, "localStorage", { configurable: true, value: refusing });
		try {
			expect(foldedOf("feature/29")).toEqual(new Set());
			expect(toggleFold("feature/29", "notes")).toBe(true);
			// (It folds for this reader, though nothing was written: the store refused.)
			expect(foldedOf("feature/29")).toEqual(new Set(["notes"]));
			expect(toggleFold("feature/29", "notes")).toBe(false);
			expect(foldedOf("feature/29")).toEqual(new Set());
		} finally {
			if (original !== undefined) {
				Object.defineProperty(window, "localStorage", original);
			}
		}
	});
});
