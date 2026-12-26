import { describe, expect, it } from "vitest";
import { parseCommand, quoteCommand } from "./shell";

describe("guard command quoting", () => {
	it.each([
		["make", "check"],
		["sh", "-c", "make check && x"],
		["echo", "a b", "it's", 'say "hi"', "back\\slash", ""],
		["cmd", "a\tb", "line\nbreak"],
	])("reads back what it wrote: %j", (...argv) => {
		expect(parseCommand(quoteCommand(argv))).toEqual(argv);
	});

	it("refuses an open quote", () => {
		expect(() => parseCommand("echo 'open")).toThrow(/unclosed quote/);
		expect(() => parseCommand('echo "open')).toThrow(/unclosed quote/);
	});

	it("keeps a backslash before anything but quote, backslash, dollar and backtick", () => {
		expect(parseCommand('echo "a\\.py"')).toEqual(["echo", "a\\.py"]);
		expect(parseCommand('echo "a\\$b"')).toEqual(["echo", "a$b"]);
	});
});
