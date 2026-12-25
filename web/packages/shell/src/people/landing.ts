import { loadGeneratedAfterSignIn } from "../generated/load";
import { loadPluginsOnce } from "../plugins/list";
import { plugins } from "../stores/plugins";
import { preferences } from "../stores/preferences";
import { landingPath } from "./nav";
import { usePeople } from "./store";

/** Where this person's navigation says to go now: `next` when asked to go on, else their
 * chosen start page, else the dashboard if readable, else the first page they may read, else
 * Account. With a `next` it goes there at once, without waiting for plugins, pages or
 * preferences; otherwise it waits for the one plugin-list request, the one generated-pages
 * request and the preferences, so a plugin's page and the start page are known. A list that
 * cannot be read leaves the shell's own pages. */
export async function landing(next: string | null = null): Promise<string> {
	if (next !== null) {
		return landingPath([], [], [], false, false, [], null, next);
	}
	await Promise.all([
		loadPluginsOnce().catch(() => {}),
		loadGeneratedAfterSignIn().catch(() => {}),
		preferences.getState().load(),
	]);
	const { viewer, reads, manages, hubAdmin } = usePeople.getState();
	const { nav, manifests } = plugins.getState();
	return landingPath(
		nav,
		manifests,
		reads,
		hubAdmin,
		viewer === "person",
		manages,
		preferences.getState().values.start_page,
		null,
	);
}
