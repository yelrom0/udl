/**
 * Personal token end dates (32.4): the server accepts an expiry at most 365 days from now, so
 * the picker's bounds and the value sent are worked out from the same rule.
 */

const DAY_MS = 24 * 60 * 60 * 1000;

function dayText(date: Date): string {
	const year = date.getFullYear();
	const month = String(date.getMonth() + 1).padStart(2, "0");
	const day = String(date.getDate()).padStart(2, "0");
	return `${year}-${month}-${day}`;
}

export function tokenMinDate(now: Date): string {
	return dayText(new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1));
}

/** The last local day whose end (23:59:59) is no later than `now` plus 365 days. */
export function tokenMaxDate(now: Date): string {
	const limit = now.getTime() + 365 * DAY_MS;
	const candidate = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 365);
	const end = new Date(
		candidate.getFullYear(),
		candidate.getMonth(),
		candidate.getDate(),
		23,
		59,
		59,
	);
	if (end.getTime() <= limit) {
		return dayText(candidate);
	}
	return dayText(new Date(candidate.getFullYear(), candidate.getMonth(), candidate.getDate() - 1));
}

/** The chosen day's end, never later than `now` plus 365 days; null for an invalid day. */
export function tokenExpiresAt(day: string, now: Date): string | null {
	const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(day);
	if (match === null) {
		return null;
	}
	const chosen = new Date(Number(match[1]), Number(match[2]) - 1, Number(match[3]), 23, 59, 59);
	if (Number.isNaN(chosen.getTime())) {
		return null;
	}
	const limit = new Date(now.getTime() + 365 * DAY_MS);
	return (chosen.getTime() > limit.getTime() ? limit : chosen).toISOString();
}
