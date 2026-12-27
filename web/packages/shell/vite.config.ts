import { copyFileSync, mkdirSync, readFileSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";
import tailwindcss from "@tailwindcss/vite";
import { tanstackRouter } from "@tanstack/router-plugin/vite";
import react from "@vitejs/plugin-react-swc";
import { defineConfig, type Plugin } from "vite";

// The shell is built into udl's package (`src/udl/interfaces/web/dist/`), and served there at
// /ui/. The dev server does the same at :5173 and proxies everything else to `udl serve`.
const repo = resolve(dirname(fileURLToPath(import.meta.url)), "..", "..", "..");

function apiDocs(): Plugin {
	let outDir = resolve(repo, "src/udl/interfaces/web/dist");
	return {
		name: "udl-api-docs",
		configResolved(config) {
			outDir = resolve(config.root, config.build.outDir);
		},
		closeBundle() {
			const out = resolve(outDir, "api-docs");
			mkdirSync(out, { recursive: true });
			const listed = JSON.parse(
				readFileSync(resolve(repo, "web/packages/shell/api-docs/files.json"), "utf8"),
			) as { swagger: string[]; redoc: string[]; starts: string[] };
			const swagger = resolve(repo, "web/node_modules/swagger-ui-dist");
			for (const file of listed.swagger) {
				copyFileSync(resolve(swagger, file), resolve(out, file));
			}
			const redoc = resolve(repo, "web/node_modules/redoc/bundles");
			for (const file of listed.redoc) {
				copyFileSync(resolve(redoc, file), resolve(out, file));
			}
			const starts = resolve(repo, "web/packages/shell/api-docs");
			for (const file of listed.starts) {
				copyFileSync(resolve(starts, file), resolve(out, file));
			}
			const fonts = resolve(repo, "web/packages/shell/src/fonts/inter");
			for (const file of ["inter-latin-wght-normal.woff2", "inter-latin-wght-italic.woff2"]) {
				copyFileSync(resolve(fonts, file), resolve(out, file));
			}
			copyFileSync(resolve(fonts, "LICENSE"), resolve(out, "LICENSE"));
			const assets = resolve(repo, "src/udl/interfaces/web/dist/assets");
			mkdirSync(assets, { recursive: true });
			copyFileSync(resolve(fonts, "LICENSE"), resolve(assets, "LICENSE"));
		},
	};
}

export default defineConfig({
	base: "/ui/",
	// (The file routes' tree is generated from `src/routes/`, before the page is built.)
	plugins: [
		tanstackRouter({ target: "react", autoCodeSplitting: false }),
		react(),
		tailwindcss(),
		apiDocs(),
	],
	build: {
		outDir: resolve(repo, "src/udl/interfaces/web/dist"),
		emptyOutDir: true,
	},
	server: {
		proxy: {
			"^/(?!ui/)": "http://127.0.0.1:8765",
		},
	},
});
