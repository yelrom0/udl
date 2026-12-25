/**
 * ---------------
 * - load.ts -
 * ---------------
 *
 * `/ui/generated.json`, into the store: what each plugin has to show, and the drawer's entry for
 * each plugin that has a page of its own. A list the page cannot read is a problem the Plugins
 * page says, never a page that fails to open.
 */

import { registerGenerated } from "../plugins/shell";
import { generated, setGenerated } from "../stores/generated";
import { workspaceFetch } from "../workspace";
import { generatedUI } from "./spec";

/** Where udl lists what a page generates from (24.3). */
export const GENERATED_URL = "/ui/generated.json";

/** Read udl's generated UI, and keep it (or why there is none). */
export async function loadGenerated(
	fetch: typeof globalThis.fetch = (input, init) => workspaceFetch(input, init),
): Promise<void> {
	try {
		const response = await fetch(GENERATED_URL, { credentials: "same-origin" });
		if (!response.ok) {
			refused = response.status === 401 || response.status === 403;
			setGenerated(null, `udl answered ${response.status}`);
			registerGenerated(null);
			return;
		}
		const ui = generatedUI(await response.json());
		if (ui === null) {
			setGenerated(null, "udl answered something that is not a generated UI");
			registerGenerated(null);
			return;
		}
		refused = false;
		setGenerated(ui, null);
		registerGenerated(ui);
	} catch (error) {
		refused = false;
		setGenerated(null, error instanceof Error ? error.message : String(error));
		registerGenerated(null);
	}
}

/** The one generated-UI request the page starts (`main.tsx`), so a signed-in page can wait for
 * it, and ask once more when it was refused before sign-in (a hub's invite or login page). */
let started: Promise<void> | null = null;
let retried: Promise<void> | null = null;
/** Whether the last answer was a refusal of the page's credentials (401 or 403): the one case
 * a signed-in page asks again. */
let refused = false;

/** Start the page's generated-UI request once (the first one, before sign-in on a hub). */
export function loadGeneratedOnce(): Promise<void> {
	started ??= loadGenerated();
	return started;
}

/** Whether a signed-in page should wait for the generated UI, or ask again: its first request
 * is still on its way, or was refused before sign-in. */
export function needsGeneratedRetry(): boolean {
	return generated.getState().ui === null && (refused || started !== null);
}

/** Ask for the generated UI once after signing in, when the first answer was refused (a hub
 * asks for a session for it, and an invite or login page has none yet). */
export function loadGeneratedAfterSignIn(): Promise<void> {
	retried ??= (async () => {
		if (started !== null) {
			await started.catch(() => {});
		}
		if (generated.getState().ui === null && refused) {
			await loadGenerated();
		}
	})();
	return retried;
}

/** Forget the shared requests (tests, which serve a different answer in each case). */
export function forgetGeneratedLoads(): void {
	started = null;
	retried = null;
	refused = false;
}
