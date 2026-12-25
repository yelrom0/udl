/**
 * The router: file routes under `src/routes/` (`routeTree.gen.ts` is theirs, generated), at
 * `/ui` — the page's base, since udl serves it there.
 */

import { createRouter } from "@tanstack/react-router";
import { parseSearch, stringifySearch } from "./routerSearch";
import { routeTree } from "./routeTree.gen";

/** The page's base: udl serves the shell at `/ui/`, or a workspace's at `/ui/w/<name>/`. */
const workspace = /^\/ui\/w\/([^/]+)/.exec(window.location.pathname);
export const BASE = workspace === null ? "/ui" : `/ui/w/${workspace[1]}`;

export const router = createRouter({
	routeTree,
	basepath: BASE,
	parseSearch,
	stringifySearch,
});

declare module "@tanstack/react-router" {
	interface Register {
		router: typeof router;
	}
}
