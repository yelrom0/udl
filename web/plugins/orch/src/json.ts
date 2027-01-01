import { count, shape, textOrNull } from "@udl/ui-sdk/read";

/** What an error says, in a line (what a store shows when a call failed). */
export function messageOf(error: unknown): string {
	return error instanceof Error ? error.message : String(error);
}

/** What a failed call carries beside its message. */
const Failure = shape({ code: textOrNull, status: count });

/** udl's error code on a failed call (when it has one), so a page can tell a gone thing from a
 * passing fault without reading the wording. */
export function codeOf(error: unknown): string | null {
	return Failure.parse(error).code;
}

/** Whether an error is udl refusing what the person may see (401/403/404, not a network error). */
export function isRefusal(error: unknown): boolean {
	const { status } = Failure.parse(error);
	return status === 401 || status === 403 || status === 404;
}
