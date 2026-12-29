import { readdirSync, readFileSync } from "node:fs";
import { join, relative } from "node:path";
import { describe, expect, it } from "vitest";

const ROOTS = ["src", join("..", "..", "plugins", "orch", "src")];

/** Files that may name `/ui/...` themselves: the address builder, the router, the workspace-free
 * sign-in routes and the shell's own fixed asset addresses. */
const ALLOWED = new Set([
	"src/workspace.ts",
	"src/router.tsx",
	"src/routes/login.tsx",
	"src/generated/load.ts",
	"src/generated/nav.ts",
	"src/plugins/list.ts",
	"src/plugins/own.ts",
	"src/plugins/panels.ts",
	"src/testing/fake.ts",
	"../../plugins/orch/src/workspace.ts",
	"../../plugins/orch/src/testing/fake.ts",
	// (Their paths are passed to projectHref, or built for it in a local variable.)
	"../../plugins/orch/src/board/features.tsx",
	"../../plugins/orch/src/keyLink.tsx",
	"../../plugins/orch/src/references.ts",
]);

function sourceFiles(root: string): string[] {
	const found: string[] = [];
	for (const entry of readdirSync(root, { withFileTypes: true })) {
		const path = join(root, entry.name);
		if (entry.isDirectory()) {
			if (entry.name !== "testing" && entry.name !== "__tests__") {
				found.push(...sourceFiles(path));
			}
		} else if (
			/\.(ts|tsx)$/.test(entry.name) &&
			!entry.name.includes(".test.") &&
			!entry.name.includes(".spec.")
		) {
			found.push(path);
		}
	}
	return found;
}

function withoutComments(text: string): string {
	return text.replace(/\/\*[\s\S]*?\*\//g, "").replace(/(^|[^:])\/\/.*$/gm, "$1");
}

describe("page addresses keep their workspace", () => {
	it("writes no /ui/ address by hand outside the one place that builds them", () => {
		const offenders: string[] = [];
		for (const root of ROOTS) {
			for (const path of sourceFiles(root)) {
				const name = relative(".", path);
				if (ALLOWED.has(name)) {
					continue;
				}
				const text = withoutComments(readFileSync(path, "utf8"));
				if (/(?<!(?:workspaceHref|projectHref|workspaceProjectHref)\()["'`]\/ui\//.test(text)) {
					offenders.push(name);
				}
			}
		}
		expect(offenders).toEqual([]);
	});
});
