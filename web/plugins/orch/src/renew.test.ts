import { describe, expect, it, vi } from "vitest";
import { RENEW_MS, renewer } from "./renew";

describe("the renewing loop", () => {
	it("asks again every 3 seconds while renewing, at most ten times, and stops", () => {
		vi.useFakeTimers();
		try {
			const run = vi.fn();
			const renew = renewer(run);
			for (let i = 0; i < 12; i += 1) {
				renew.again();
				vi.advanceTimersByTime(RENEW_MS);
			}
			expect(renew.renewals).toBe(10);
			expect(run).toHaveBeenCalledTimes(10);
			renew.reset();
			renew.again();
			vi.advanceTimersByTime(RENEW_MS);
			expect(run).toHaveBeenCalledTimes(11);
			renew.again();
			renew.stop();
			vi.advanceTimersByTime(RENEW_MS);
			expect(run).toHaveBeenCalledTimes(11);
		} finally {
			vi.useRealTimers();
		}
	});
});
