/** Every text box with more than one line is the shared `TextBox` (45.47): with a plain
 * `<textarea>`, a person's Vim or Emacs keys would work in one box and not in the next. */

import { readdirSync, readFileSync } from "node:fs";
import path from "node:path";
import { expect, it } from "vitest";

const WEB = path.resolve(import.meta.dirname, "../../..");

/** The source files with components in them, of every package and every plugin of udl's own. */
function components(): string[] {
	return ["packages", "plugins"].flatMap((kind) =>
		readdirSync(path.join(WEB, kind)).flatMap((name) => {
			const src = path.join(WEB, kind, name, "src");
			try {
				return readdirSync(src, { recursive: true, encoding: "utf8" })
					.filter((file) => file.endsWith(".tsx") && !file.endsWith(".test.tsx"))
					.map((file) => path.relative(WEB, path.join(src, file)));
			} catch {
				// (A package with no `src`.)
				return [];
			}
		}),
	);
}

it("finds the components of the shell, of the shared parts and of the plugins", () => {
	const found = components();
	expect(found).toContain("packages/shell/src/routes/account.tsx");
	expect(found).toContain("plugins/orch/src/chat/composer.tsx");
});

it("has no plain textarea outside the shared one", () => {
	const plain = components().filter((file) =>
		readFileSync(path.join(WEB, file), "utf8").includes("<textarea"),
	);
	expect(plain).toEqual(["packages/ui/src/TextBox.tsx"]);
});
