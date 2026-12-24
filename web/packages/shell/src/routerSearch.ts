/**
 * The router's search values, as the address writes them: every value is text, never JSON
 * (29.18). A task's key `42.8` stays `"42.8"`, not the number 42.8; a value written twice keeps
 * its first, as `URLSearchParams.get` does; and writing a string never puts quotes around one
 * that looks like JSON.
 */

/** Every value of `search` as text, the first of a name given twice. */
export function parseSearch(search: string): Record<string, string> {
	const said: Record<string, string> = {};
	for (const [name, value] of new URLSearchParams(search)) {
		if (!Object.hasOwn(said, name)) {
			said[name] = value;
		}
	}
	return said;
}

/** `search` as the address's query, writing every value as text without quoting it. */
export function stringifySearch(search: Record<string, unknown>): string {
	const params = new URLSearchParams();
	for (const [name, value] of Object.entries(search)) {
		if (value === undefined) {
			continue;
		}
		params.set(name, typeof value === "string" ? value : textOf(value));
	}
	const written = params.toString();
	return written === "" ? "" : `?${written}`;
}

/** A value that is not text, as its text (`true`, `42.8`, `{"a":1}`), not as a quoted string. */
function textOf(value: unknown): string {
	if (typeof value === "object") {
		try {
			return JSON.stringify(value) ?? String(value);
		} catch {
			return String(value);
		}
	}
	return String(value);
}
