/** What udl answers, and what the browser keeps, is read with a schema (45.48, 45.49): a cast only
 * tells the compiler what a value should be, and a page then breaks on one that isn't. */

import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { expect, it } from "vitest";

const WEB = path.resolve(import.meta.dirname, "../../..");

/** The source files of every package and every plugin of udl's own, with what they say. */
const SOURCES = ["packages", "plugins"].flatMap((kind) =>
	readdirSync(path.join(WEB, kind)).flatMap((name) => {
		const src = path.join(WEB, kind, name, "src");
		try {
			return readdirSync(src, { recursive: true, encoding: "utf8" })
				.filter((file) => /\.tsx?$/.test(file) && !/\.(test|d)\.tsx?$|^testing\//.test(file))
				.map((file) => ({
					file: path.relative(WEB, path.join(src, file)),
					text: readFileSync(path.join(src, file), "utf8"),
				}));
		} catch {
			// (A package with no `src`.)
			return [];
		}
	}),
);

/** The lines that `found` picks, each after its file. */
const lines = (found: (line: string) => boolean): string[] =>
	SOURCES.flatMap(({ file, text }) =>
		text
			.split("\n")
			.filter(found)
			.map((line) => `${file}: ${line.trim()}`),
	);

it("looks at the shell, at the plugin kit and at the plugins", () => {
	const files = SOURCES.map(({ file }) => file);
	expect(files).toContain("packages/shell/src/people/api.ts");
	expect(files).toContain("packages/sdk/src/read.ts");
	expect(files).toContain("plugins/orch/src/model.ts");
});

it("gives JSON to a schema as soon as it is parsed", () => {
	expect(
		lines((line) => /JSON\.parse\(/.test(line) && !/parse\([^"]*JSON\.parse\(/.test(line)),
	).toEqual([]);
});

it("says of no value that it is an object with fields without having looked", () => {
	expect(lines((line) => /\bas (Record<\s*string,\s*unknown>|Record<$|\{ )/.test(line))).toEqual(
		[],
	);
});
