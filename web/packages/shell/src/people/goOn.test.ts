import { afterEach, describe, expect, it } from "vitest";
import { baseOfAddress, nextPath, safeNext } from "./goOn";

afterEach(() => {
	window.history.replaceState({}, "", "/");
});

describe("going on after a sign-in", () => {
	it("names the whole workspace part of an address", () => {
		expect(baseOfAddress("/ui/w/ud/x")).toBe("/ui/w/ud");
		expect(baseOfAddress("/ui/w/udl/x")).toBe("/ui/w/udl");
		expect(baseOfAddress("/ui/x")).toBe("/ui");
	});

	it("does not take one workspace for the start of another", () => {
		window.history.replaceState({}, "", "/ui/w/ud/x");
		expect(nextPath("/ui/w/udl/x")).toBe("/w/udl/x");
		expect(nextPath("/ui/w/ud/x")).toBe("/x");
		expect(nextPath("/ui/x")).toBe("/x");
	});

	it("keeps only addresses under /ui on this origin", () => {
		expect(safeNext(undefined)).toBeNull();
		expect(safeNext("https://elsewhere.example/ui/x")).toBeNull();
		expect(safeNext("/other")).toBeNull();
		expect(safeNext("/ui/w/udl/p/orch/board?project=p")).toBe("/ui/w/udl/p/orch/board?project=p");
	});
});
