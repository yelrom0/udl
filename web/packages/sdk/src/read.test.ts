/** The blocks the plugin reads udl's answers with (45.48): lenient, so a page never goes blank. */

import { describe, expect, it } from "vitest";
import { config } from "zod/mini";
import {
	anyJson,
	count,
	decimal,
	filled,
	flag,
	jsonIfSent,
	jsonObject,
	list,
	made,
	number,
	objectOrNull,
	oneOf,
	onlyTexts,
	onUnlessOff,
	onUnlessSent,
	orNull,
	record,
	shape,
	some,
	someByKey,
	stored,
	text,
	textIfSent,
	textOr,
	textOrNull,
	wordOr,
	yesNoOrNull,
} from "./read";

/** Everything a field can hold in JSON, and nothing at all. */
const ANY = [undefined, null, "", "a", "3.5", 0, 2, true, false, [], ["a", 1], {}, { a: "b" }];

/** What `read` makes of each of them. */
const all = (read: { parse: (value: unknown) => unknown }): unknown[] =>
	ANY.map((value) => read.parse(value));

it("never makes code to read with, which udl's page rules would refuse", () => {
	expect(config().jitless).toBe(true);
});

describe("one value", () => {
	it("is text, or an empty one", () => {
		expect(all(text)).toEqual(["", "", "", "a", "3.5", "", "", "", "", "", "", "", ""]);
	});

	it("is text, or the one that stands in", () => {
		expect(textOr("manual").parse(undefined)).toBe("manual");
		expect(textOr("manual").parse(3)).toBe("manual");
		expect(textOr("manual").parse("")).toBe("");
	});

	it("is text, or null; an empty one counts only for `textOrNull`", () => {
		const nothing = Array.from({ length: 8 }, () => null);
		expect(all(textOrNull)).toEqual([null, null, "", "a", "3.5", ...nothing]);
		expect(all(filled)).toEqual([null, null, null, "a", "3.5", ...nothing]);
	});

	it("is text, and not there at all when it wasn't sent", () => {
		const state = shape({ checks: textIfSent });
		expect(state.parse({ checks: "pass" })).toStrictEqual({ checks: "pass" });
		expect(state.parse({})).toStrictEqual({});
		expect(state.parse({ checks: 3 }).checks).toBeUndefined();
	});

	it("is a number, or 0, or null for a count that wasn't sent", () => {
		expect(all(number)).toEqual([0, 0, 0, 0, 0, 0, 2, 0, 0, 0, 0, 0, 0]);
		expect(count.parse(undefined)).toBeNull();
		expect(count.parse("3")).toBeNull();
		expect(count.parse(0)).toBe(0);
	});

	it("is a decimal, sent as a number or as text", () => {
		expect(all(decimal).slice(0, 7)).toEqual([null, null, null, null, 3.5, 0, 2]);
		for (const other of ["  ", "Infinity", true, [], {}]) {
			expect(decimal.parse(other)).toBeNull();
		}
	});

	it("is on only when it is true, and can be unknown", () => {
		expect(all(flag).filter((one) => one === true)).toHaveLength(1);
		expect(flag.parse("true")).toBe(false);
		expect(yesNoOrNull.parse(false)).toBe(false);
		expect(yesNoOrNull.parse(true)).toBe(true);
		expect(yesNoOrNull.parse("no")).toBeNull();
	});

	it("is one of a few words, or null", () => {
		const size = oneOf(["S", "M"]);
		expect(size.parse("S")).toBe("S");
		expect(size.parse("XXL")).toBeNull();
		expect(size.parse(undefined)).toBeNull();
	});
});

describe("what stands in for a value that wasn't sent", () => {
	it("is on for a switch that an older udl doesn't send", () => {
		expect(onUnlessSent.parse(undefined)).toBe(true);
		expect(onUnlessSent.parse(true)).toBe(true);
		for (const other of [false, null, "true", 1]) {
			expect(onUnlessSent.parse(other)).toBe(false);
		}
	});

	it("is on for a switch that only `false` turns off", () => {
		expect(onUnlessOff.parse(false)).toBe(false);
		for (const other of [undefined, null, true, "false", 0]) {
			expect(onUnlessOff.parse(other)).toBe(true);
		}
	});

	it("is the one word of a few that is named", () => {
		const who = wordOr(["me", "all"], "me");
		expect(who.parse("all")).toBe("all");
		expect(who.parse("nobody")).toBe("me");
		expect(who.parse(undefined)).toBe("me");
	});

	it("is an empty object for one that is kept as it came", () => {
		const sent = { path: "a", deep: [1, { b: null }] };
		expect(jsonObject.parse(sent)).toEqual(sent);
		for (const other of [undefined, null, "a", [1]]) {
			expect(jsonObject.parse(other)).toEqual({});
		}
	});
});

describe("several values", () => {
	it("are a list of what each of them is read as, or an empty list", () => {
		expect(list(text).parse(["a", 1, null])).toEqual(["a", "", ""]);
		expect(list(text).parse({ a: "b" })).toEqual([]);
		expect(list(text).parse(undefined)).toEqual([]);
	});

	it("are only the texts of a list, where anything else is left out", () => {
		expect(onlyTexts.parse(["a", 1, null, "b"])).toEqual(["a", "b"]);
		expect(onlyTexts.parse("a")).toEqual([]);
	});

	it("are an object by its keys", () => {
		expect(record(number).parse({ a: 1, b: "2" })).toEqual({ a: 1, b: 0 });
		expect(record(number).parse([1])).toEqual({});
	});
});

describe("the items that can be read", () => {
	const row = made(shape({ name: filled }), ({ name }) => (name === null ? null : { name }));

	it("are a list, where the ones that say nothing are left out", () => {
		const rows = some(row);
		expect(rows.parse([{ name: "a" }, { name: "" }, 3, null, { name: "b" }])).toEqual([
			{ name: "a" },
			{ name: "b" },
		]);
		expect(rows.parse({ name: "a" })).toEqual([]);
		expect(rows.parse(undefined)).toEqual([]);
	});

	it("are an object by its keys, where the ones that say nothing are left out", () => {
		const rows = someByKey(row);
		expect(rows.parse({ one: { name: "a" }, two: {}, three: null })).toEqual({
			one: { name: "a" },
		});
		expect(rows.parse(["a"])).toEqual({});
		expect(rows.parse(null)).toEqual({});
	});
});

describe("JSON, kept as it came", () => {
	it("is anything that JSON can hold", () => {
		const deep = { a: [1, { b: null }] };
		expect(anyJson.parse(deep)).toBe(deep);
		expect(anyJson.parse(null)).toBeNull();
		expect(anyJson.parse("a")).toBe("a");
	});

	it("is null when nothing was sent", () => {
		expect(anyJson.parse(undefined)).toBeNull();
		expect(shape({ schema: anyJson }).parse({})).toEqual({ schema: null });
		expect(shape({ schema: jsonIfSent }).parse({}).schema).toBeUndefined();
		expect(shape({ schema: jsonIfSent }).parse({ schema: null })).toEqual({ schema: null });
	});
});

describe("a shape", () => {
	const person = shape({ name: text, age: count, pets: list(shape({ name: text })) });

	it("has every field, whatever was sent, and none that it doesn't know", () => {
		const nobody = { name: "", age: null, pets: [] };
		for (const other of [undefined, null, "a", 3, true, [], ["a"], {}]) {
			expect(person.parse(other)).toEqual(nobody);
		}
		expect(person.parse({ name: "Ada", pets: [{ name: "Cat" }, null], new: 1 })).toEqual({
			name: "Ada",
			age: null,
			pets: [{ name: "Cat" }, { name: "" }],
		});
	});

	it("is the reader's own each time: never frozen, and never shared with another answer", () => {
		const held = shape({ tags: list(text), input: jsonObject, sizes: record(number), person });
		const one = held.parse({ tags: null, input: 3 });
		const other = held.parse({ tags: null, input: 3 });
		for (const part of [one, one.tags, one.input, one.sizes, one.person, one.person.pets]) {
			expect(Object.isFrozen(part)).toBe(false);
		}
		expect(one.tags).not.toBe(other.tags);
		expect(one.input).not.toBe(other.input);
		expect(one.person.pets).not.toBe(other.person.pets);
	});

	it("can be missing", () => {
		expect(orNull(person).parse(null)).toBeNull();
		expect(orNull(person).parse(undefined)).toBeNull();
		expect(orNull(person).parse({ name: "Ada" })).toMatchObject({ name: "Ada" });
	});

	it("can be missing for anything that isn't an object", () => {
		for (const other of [null, undefined, "a", 3, []]) {
			expect(objectOrNull(person).parse(other)).toBeNull();
		}
		expect(objectOrNull(person).parse({})).toEqual({ name: "", age: null, pets: [] });
	});

	it("has the fields that are read in two steps when they weren't sent", () => {
		const order = shape({ cost: decimal, by: person, boss: orNull(person), tags: onlyTexts });
		expect(order.parse({})).toEqual({
			cost: null,
			by: { name: "", age: null, pets: [] },
			boss: null,
			tags: [],
		});
	});

	it("can be made into another one", () => {
		const rate = made(shape({ model: text, cost: shape({ hours: number }) }), (one) => ({
			model: one.model,
			hours: one.cost.hours,
		}));
		expect(rate.parse({ model: "a", cost: { hours: 2 } })).toEqual({ model: "a", hours: 2 });
		expect(list(rate).parse([null])).toEqual([{ model: "", hours: 0 }]);
	});
});

describe("what this browser keeps", () => {
	const draft = objectOrNull(shape({ text, tags: onlyTexts }));

	it("is read like an answer", () => {
		expect(stored('{"text":"a","tags":["b",1]}', draft)).toEqual({ text: "a", tags: ["b"] });
		expect(stored("{}", draft)).toEqual({ text: "", tags: [] });
	});

	it("is null when nothing is kept, or when it can't be read", () => {
		for (const kept of [null, "", "{not json", "null", "[]", "7"]) {
			expect(stored(kept, draft)).toBeNull();
		}
	});
});
