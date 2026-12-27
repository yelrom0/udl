/** How long a list that says it is renewing waits before asking again. */
export const RENEW_MS = 3000;
/** How many times a renewing list asks again at most. */
export const RENEW_AT_MOST = 10;

/** One renewing loop: asks again after `RENEW_MS` while renewing, at most `RENEW_AT_MOST` times. */
export interface Renewer {
	/** A renewing answer arrived: schedule the next ask if the limit is not reached. */
	again(): void;
	/** A fresh read started: forget the old count and cancel a waiting timer. */
	reset(): void;
	stop(): void;
	readonly renewals: number;
}

/** Make a renewing loop that calls `run` after each renewal delay. */
export function renewer(run: () => void): Renewer {
	let timer: ReturnType<typeof setTimeout> | undefined;
	let stopped = false;
	let count = 0;
	return {
		get renewals(): number {
			return count;
		},
		reset(): void {
			count = 0;
			if (timer !== undefined) {
				clearTimeout(timer);
				timer = undefined;
			}
		},
		again(): void {
			if (stopped || count >= RENEW_AT_MOST) {
				return;
			}
			count += 1;
			if (timer !== undefined) {
				clearTimeout(timer);
			}
			timer = setTimeout(() => {
				timer = undefined;
				run();
			}, RENEW_MS);
		},
		stop(): void {
			stopped = true;
			if (timer !== undefined) {
				clearTimeout(timer);
				timer = undefined;
			}
		},
	};
}
