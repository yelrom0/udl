/** Words for the OAuth pages (32.9-pages): the scopes a program asks for, and the ones it has. */

export function scopeLabel(scope: string): string {
	switch (scope) {
		case "read":
			return "Read";
		case "write":
			return "Write";
		default:
			return scope;
	}
}

export function scopesInWords(scopes: readonly string[]): string {
	const read = scopes.includes("read");
	const write = scopes.includes("write");
	if (read && write) {
		return "Read and change data";
	}
	if (read) {
		return "Read data";
	}
	if (write) {
		return "Change data";
	}
	return scopes.length === 0 ? "No access" : scopes.join(", ");
}
