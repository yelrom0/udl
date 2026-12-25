/**
 * The page's start: the theme as the user last chose it (and following the system while that
 * is the choice), then the router's first page.
 */

import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { loadGeneratedOnce } from "./generated/load";
import { loadPluginsOnce } from "./plugins/list";
import { onNavigate, routerNavigation } from "./plugins/navigation";
import { BASE, router } from "./router";
import { applyTheme, followSystem, theme } from "./stores/theme";
import "./index.css";

const root = document.getElementById("root");
if (root === null) {
	throw new Error("the page has no #root");
}
applyTheme(theme.getState().current);
followSystem();
// (The UI plugins udl lists, into the page's registry: before the first route is drawn, so a
// plugin's nav item is there from the start. A list that cannot be read is a problem the
// Plugins page shows, never a page that fails to open.)
void loadPluginsOnce();
// (What each plugin has to show (24.6): its operations, settings, accounts and event types, and
// the drawer's entry for a plugin with a page of its own. Read beside the plugins' list.)
void loadGeneratedOnce();
// (A plugin's `ctx.navigate("/sites")` is a path of the page's: the router moves, with its
// basepath, instead of the browser loading `/sites` from udl.)
onNavigate(routerNavigation(router.history, BASE));
async function routeToWorkspace(): Promise<boolean> {
	const pathname = window.location.pathname;
	if (pathname.startsWith("/ui/w/") || !pathname.startsWith("/ui")) {
		return true;
	}
	const rest = pathname.slice("/ui".length) || "/";
	if (
		["/login", "/invite", "/reset", "/pair", "/authorize", "/device"].some(
			(one) => rest === one || rest.startsWith(`${one}/`),
		)
	) {
		return true;
	}
	try {
		const workspaces = await globalThis.fetch("/session/workspaces", {
			credentials: "same-origin",
		});
		if (!workspaces.ok) {
			return true;
		}
		const body: unknown = await workspaces.json();
		const names =
			typeof body === "object" &&
			body !== null &&
			"workspaces" in body &&
			Array.isArray(body.workspaces)
				? body.workspaces.filter((one): one is string => typeof one === "string")
				: [];
		if (names.length === 0) {
			return true;
		}
		let last: string | null = null;
		const saved = await globalThis.fetch("/session/preferences", {
			credentials: "same-origin",
		});
		if (saved.ok) {
			const values: unknown = await saved.json();
			if (typeof values === "object" && values !== null && "workspace" in values) {
				const value = values.workspace;
				if (
					typeof value === "object" &&
					value !== null &&
					"name" in value &&
					typeof value.name === "string"
				) {
					last = value.name;
				}
			}
		}
		const chosen =
			(last !== null && names.includes(last) ? last : null) ??
			(names.includes("default") ? "default" : (names[0] ?? "default"));
		const target = `/ui/w/${encodeURIComponent(chosen)}${rest}${window.location.search}${window.location.hash}`;
		if (target !== `${pathname}${window.location.search}${window.location.hash}`) {
			window.location.replace(target);
			return false;
		}
	} catch {
		// (A page that cannot ask keeps its plain `/ui/` address: the server answers `default`.)
	}
	return true;
}

void routeToWorkspace().then((start) => {
	if (!start) {
		return;
	}
	createRoot(root).render(
		<StrictMode>
			<RouterProvider router={router} />
		</StrictMode>,
	);
});
