/**
 * The page's start: the theme as the user last chose it (and following the system while that
 * is the choice), then the router's first page.
 */

import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { loadGeneratedOnce } from "./generated/load";
import { loadPluginsOnce } from "./plugins/list";
import { anchorClicks, onNavigate, routerNavigation } from "./plugins/navigation";
import { BASE, router } from "./router";
import { applyTheme, followSystem, theme } from "./stores/theme";
import { followTyping } from "./stores/typing";
import { routeToWorkspace } from "./workspace";
import "./index.css";

const root = document.getElementById("root");
if (root === null) {
	throw new Error("the page has no #root");
}
applyTheme(theme.getState().current);
followSystem();
followTyping();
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
anchorClicks(router.history, BASE);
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
