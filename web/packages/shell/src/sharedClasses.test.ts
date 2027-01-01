import { execFile } from "node:child_process";
import { mkdtempSync, readdirSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { promisify } from "node:util";
import { describe, expect, it } from "vitest";

/** The literal parts of a backtick template that starts at `start`, without its `${…}`. */
function templateText(source: string, start: number): string {
	let at = start + 1;
	let depth = 0;
	let text = "";
	while (at < source.length) {
		const character = source[at];
		if (character === undefined) {
			break;
		}
		if (character === "\\") {
			if (depth === 0) {
				text += source[at + 1] ?? "";
			}
			at += 2;
			continue;
		}
		if (depth === 0 && character === "`") {
			break;
		}
		if (depth === 0 && character === "$" && source[at + 1] === "{") {
			depth = 1;
			at += 2;
			continue;
		}
		if (depth > 0) {
			if (character === "{") {
				depth += 1;
			} else if (character === "}") {
				depth -= 1;
			} else if (character === "`") {
				at += 1;
				while (at < source.length && source[at] !== "`") {
					at += source[at] === "\\" ? 2 : 1;
				}
			}
			at += 1;
			continue;
		}
		text += character;
		at += 1;
	}
	return text;
}

/** Every class name a component in `packages/ui/src` puts on an element. */
function sharedClasses(uiSrc: string): string[] {
	const found = new Set<string>();
	for (const name of readdirSync(uiSrc)) {
		if (!/\.tsx?$/.test(name) || /\.test\./.test(name)) {
			continue;
		}
		const text = readFileSync(path.join(uiSrc, name), "utf8");
		const opening = /className\s*(?:=|:)\s*\{?\s*(?=["'`])/g;
		for (const match of text.matchAll(opening)) {
			const quoteAt = (match.index ?? 0) + match[0].length;
			const quote = text[quoteAt];
			let literal = "";
			if (quote === "`") {
				literal = templateText(text, quoteAt);
			} else if (quote === '"' || quote === "'") {
				const close = text.indexOf(quote, quoteAt + 1);
				if (close < 0) {
					continue;
				}
				literal = text.slice(quoteAt + 1, close);
			}
			for (const token of literal.split(/\s+/)) {
				if (token !== "" && !token.endsWith("-")) {
					found.add(token);
				}
			}
		}
	}
	return [...found].sort();
}

/** Every CSS file a Vite build wrote under `out`. */
function builtStyles(out: string): string {
	return readdirSync(out, { recursive: true, withFileTypes: true })
		.filter((entry) => entry.isFile() && entry.name.endsWith(".css"))
		.map((entry) => readFileSync(path.join(entry.parentPath, entry.name), "utf8"))
		.join("\n");
}

/** The class as a style sheet writes it: `max-sm:fixed` is `.max-sm\:fixed` there. */
function selectorOf(name: string): string {
	return `.${name.replace(/[^\w-]/g, "\\$&")}`;
}

function missingClasses(css: string, classes: readonly string[]): string[] {
	return classes.filter((name) => {
		const literal = selectorOf(name).replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
		return !new RegExp(`${literal}(?![\\w-])`).test(css);
	});
}

// (Not minified: only the style sheets are read, and the scripts take most of a build's time.)
async function build(cwd: string, out: string): Promise<string> {
	await promisify(execFile)(
		"pnpm",
		["exec", "vite", "build", "--minify", "false", "--outDir", out],
		{ cwd },
	);
	return builtStyles(out);
}

/** 45.31: the shell and the orchestrator both style every class a shared component uses. */
describe("the shared components' styles", () => {
	it("are found as a style sheet writes them, and missed when they aren't there", () => {
		const css = ".flex{}.max-sm\\:fixed{}.max-w-\\[calc\\(100vw-1rem\\)\\]{}.mt-20{}";
		const there = ["flex", "max-sm:fixed", "max-w-[calc(100vw-1rem)]"];
		expect(missingClasses(css, there)).toEqual([]);
		expect(missingClasses(css, ["max-sm:flex", "mt-2", "fixed"])).toEqual([
			"max-sm:flex",
			"mt-2",
			"fixed",
		]);
	});

	it("are in both built style sheets", async () => {
		const shell = process.cwd();
		const uiSrc = path.resolve(shell, "../ui/src");
		const orch = path.resolve(shell, "../../plugins/orch");
		const classes = sharedClasses(uiSrc);
		expect(classes.length).toBeGreaterThan(0);
		const scratch = mkdtempSync(path.join(tmpdir(), "udl-shared-classes-"));
		try {
			const shellOut = path.join(scratch, "shell");
			const orchOut = path.join(scratch, "orch");
			const [shellCss, orchCss] = await Promise.all([build(shell, shellOut), build(orch, orchOut)]);
			expect(missingClasses(shellCss, classes)).toEqual([]);
			expect(missingClasses(orchCss, classes)).toEqual([]);
		} finally {
			rmSync(scratch, { recursive: true, force: true });
		}
	});
});
