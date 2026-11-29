import { describe, expect, it } from "vitest";
import { counted, money } from "./format";

describe("what a person reads (29.6-usage)", () => {
	it("counts with thousands separators", () => {
		expect(counted(0)).toBe("0");
		expect(counted(999)).toBe("999");
		expect(counted(1000)).toBe("1,000");
		expect(counted(1_234_567)).toBe("1,234,567");
	});

	it("writes money as money: whole dollars bare, a part of one with both cents", () => {
		expect(money(0)).toBe("$0");
		expect(money(8)).toBe("$8");
		expect(money(6.3)).toBe("$6.30");
		expect(money(0.1)).toBe("$0.10");
		expect(money(1234.5)).toBe("$1,234.50");
		// (udl sends money as a `Decimal` string, and `usageOf` reads it as a number first: what
		// arrives here is a number, and what a key's balance is to the cent is kept.)
		expect(money(1.005)).toBe("$1.01");
	});
});
