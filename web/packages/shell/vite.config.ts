import { copyFileSync, mkdirSync } from "node:fs";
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
	return {
		name: "udl-api-docs",
		closeBundle() {
			const out = resolve(repo, "src/udl/interfaces/web/dist/api-docs");
			mkdirSync(out, { recursive: true });
			const swagger = resolve(repo, "web/node_modules/swagger-ui-dist");
			for (const file of [
				"swagger-ui-bundle.js",
				"swagger-ui-standalone-preset.js",
				"swagger-ui.css",
			]) {
				copyFileSync(resolve(swagger, file), resolve(out, file));
			}
			copyFileSync(
				resolve(repo, "web/node_modules/redoc/bundles/redoc.standalone.js"),
				resolve(out, "redoc.standalone.js"),
			);
			const starts = resolve(repo, "web/packages/shell/api-docs");
			for (const file of ["swagger-initializer.js", "redoc-initializer.js"]) {
				copyFileSync(resolve(starts, file), resolve(out, file));
			}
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
