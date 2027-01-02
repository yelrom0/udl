import { describe, expect, it } from "vitest";
import { forWhom } from "./forWhom";

describe("who a question or a to-do is for (45.55)", () => {
	it.each([
		["humans", true, false, "for anyone"],
		["", false, false, "for anyone"],
		["user:kim", true, false, "for you"],
		["user:kim", false, false, "for kim"],
		["claude", false, false, "for claude"],
		["role:cashier", true, false, "for role cashier"],
		["group:floor", false, false, "for group floor"],
		["user:kim", true, true, "for anyone: kim isn't here any more"],
		["group:floor", false, true, "for anyone: group floor isn't here any more"],
	])("says %s (mine: %s, returned: %s) as “%s”", (address, mine, returned, said) => {
		expect(forWhom(address, { for_me: mine, returned })).toBe(said);
	});
});
