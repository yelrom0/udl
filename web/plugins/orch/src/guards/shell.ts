/** Shell-style quoting and reading back of a guard's command arguments. */

const SAFE = /^[A-Za-z0-9_@%+=:,./-]+$/;

/** `argv` written so that `parseCommand` reads the same arguments back. */
export function quoteCommand(argv: readonly string[]): string {
	return argv
		.map((arg) => {
			if (arg === "") {
				return "''";
			}
			if (SAFE.test(arg)) {
				return arg;
			}
			return `'${arg.replaceAll("'", "'\\''")}'`;
		})
		.join(" ");
}

/** Read a shell-like command line into arguments; an open quote is an error. */
export function parseCommand(text: string): string[] {
	const out: string[] = [];
	let current = "";
	let started = false;
	let quote: "'" | '"' | null = null;
	for (let i = 0; i < text.length; i++) {
		const ch = text[i] ?? "";
		if (quote === "'") {
			if (ch === "'") {
				quote = null;
			} else {
				current += ch;
			}
			continue;
		}
		if (quote === '"') {
			if (ch === '"') {
				quote = null;
			} else if (ch === "\\" && i + 1 < text.length) {
				const next = text[i + 1] ?? "";
				if (next === '"' || next === "\\" || next === "$" || next === "`") {
					i++;
					current += next;
				} else {
					current += ch;
				}
			} else {
				current += ch;
			}
			continue;
		}
		if (ch === "'" || ch === '"') {
			quote = ch;
			started = true;
			continue;
		}
		if (ch === "\\" && i + 1 < text.length) {
			i++;
			current += text[i] ?? "";
			started = true;
			continue;
		}
		if (/\s/.test(ch)) {
			if (started) {
				out.push(current);
				current = "";
				started = false;
			}
			continue;
		}
		current += ch;
		started = true;
	}
	if (quote !== null) {
		throw new Error("unclosed quote");
	}
	if (started) {
		out.push(current);
	}
	return out;
}
