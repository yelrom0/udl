import { describe, expect, it } from "vitest";
import { searchOf } from "./plugins/routes";
import { parseSearch, stringifySearch } from "./routerSearch";

describe("the router's search values", () => {
	it("reads every value as written, never as JSON", () => {
		const written =
			"?q=42.8&key=1.10&count=42&flag=true&nothing=null&json=%7B%22a%22%3A1%7D&zeros=007&empty=";
		expect(parseSearch(written)).toEqual({
			q: "42.8",
			key: "1.10",
			count: "42",
			flag: "true",
			nothing: "null",
			json: '{"a":1}',
			zeros: "007",
			empty: "",
		});
	});

	it("hands searchOf each value as written", () => {
		const written = stringifySearch({
			number: "42.8",
			key: "1.10",
			whole: "42",
			flag: "true",
			nothing: "null",
			json: '{"a":1}',
			zeros: "007",
			empty: "",
		});
		expect(searchOf(parseSearch(written))).toEqual({
			number: "42.8",
			key: "1.10",
			whole: "42",
			flag: "true",
			nothing: "null",
			json: '{"a":1}',
			zeros: "007",
			empty: "",
		});
	});

	it("keeps the first value when a name is given twice", () => {
		expect(parseSearch("?q=42.8&q=1.10")).toEqual({ q: "42.8" });
	});

	it("writes text as it is, without quoting what looks like JSON", () => {
		expect(stringifySearch({ q: "42.8", key: "1.10", json: '{"a":1}', empty: "" })).toBe(
			"?q=42.8&key=1.10&json=%7B%22a%22%3A1%7D&empty=",
		);
	});

	it("keeps a quoted value's quotes", () => {
		const written = stringifySearch({ q: '"42.8"' });
		expect(written).toBe("?q=%2242.8%22");
		expect(searchOf(parseSearch(written))).toEqual({ q: '"42.8"' });
	});

	it("writes non-text values as their text and skips what is absent", () => {
		const cyclic: Record<string, unknown> = {};
		cyclic.self = cyclic;
		const written = stringifySearch({
			skip: undefined,
			yes: true,
			no: null,
			count: 42.8,
			object: { a: 1 },
			gone: { toJSON: () => undefined },
			cyclic,
		});
		expect(parseSearch(written)).toEqual({
			yes: "true",
			no: "null",
			count: "42.8",
			object: '{"a":1}',
			gone: "[object Object]",
			cyclic: "[object Object]",
		});
	});

	it("writes an empty search as no query", () => {
		expect(parseSearch("")).toEqual({});
		expect(stringifySearch({})).toBe("");
	});
});
