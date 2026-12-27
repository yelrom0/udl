import { execFileSync } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";

/** 45.31: the markdown reader (marked + dompurify) is lazy, not in the shell's first load. */
describe("the shell's first load", () => {
	it("does not carry the markdown reader", () => {
		const shell = process.cwd();
		const out = mkdtempSync(path.join(tmpdir(), "udl-shell-first-load-"));
		try {
			execFileSync("pnpm", ["exec", "vite", "build", "--outDir", out], {
				cwd: shell,
				stdio: "ignore",
			});
			const html = readFileSync(path.join(out, "index.html"), "utf8");
			const assets = [...html.matchAll(/(?:src|href)="(\/ui\/assets\/[^"]+)"/g)].map(
				(match) => match[1] ?? "",
			);
			expect(assets.length).toBeGreaterThan(0);
			for (const asset of assets) {
				expect(asset).not.toMatch(/markdown/i);
				const file = path.join(out, "assets", path.basename(asset));
				expect(existsSync(file), asset).toBe(true);
				const body = readFileSync(file, "utf8");
				expect(body, asset).not.toContain("DOMPurify");
				expect(body, asset).not.toContain("parseInline");
				expect(body, asset).not.toContain("udl-code-head");
				expect(body, asset).not.toContain("udl-md");
			}
		} finally {
			rmSync(out, { recursive: true, force: true });
		}
	});
});
