/**
 * Where a workspace change goes: the same page when it exists in the new workspace, else the
 * start page. The shell's own pages stay; a plugin page stays only when the new workspace lists
 * that plugin and that page (and the page is not one thing, whose key belongs to the old
 * workspace); a panel, an unknown plugin, or a list that does not answer within two seconds goes
 * to the start page. The query and hash are always dropped.
 */

import { GENERATED_URL } from "./generated/load";
import { PLUGINS_URL } from "./plugins/list";
import { matchRoute } from "./plugins/routes";
import { WORKSPACE_HEADER } from "./workspace";

/** Where a change to `name` goes from `path` (a router path under the shell's base). */
export async function destinationInWorkspace(
	name: string,
	path: string,
	options: { readonly fetch?: typeof globalThis.fetch; readonly timeoutMs?: number } = {},
): Promise<string> {
	const here = path === "" ? "/" : path;
	if (here === "/panel" || here.startsWith("/panel/")) {
		return "/";
	}
	if (!here.startsWith("/p/")) {
		return here;
	}
	const after = here.slice("/p/".length);
	const slash = after.indexOf("/");
	const rawPlugin = slash < 0 ? after : after.slice(0, slash);
	const rest = slash < 0 ? "" : after.slice(slash + 1);
	let plugin: string;
	try {
		plugin = decodeURIComponent(rawPlugin);
	} catch {
		return "/";
	}
	const doFetch = options.fetch ?? globalThis.fetch;
	let timer: ReturnType<typeof setTimeout> | undefined;
	const timeout = new Promise<null>((resolve) => {
		timer = setTimeout(() => resolve(null), options.timeoutMs ?? 2_000);
	});
	const load = async (url: string): Promise<unknown> => {
		const answer = await doFetch(url, {
			credentials: "same-origin",
			headers: { [WORKSPACE_HEADER]: name },
		});
		if (!answer.ok) {
			throw new Error(`${url}: ${answer.status}`);
		}
		return answer.json();
	};
	const loaded = Promise.all([load(PLUGINS_URL), load(GENERATED_URL)]).catch(() => null);
	const both = await Promise.race([loaded, timeout]);
	if (timer !== undefined) {
		clearTimeout(timer);
	}
	if (both === null) {
		return "/";
	}
	const [pluginsBody, generatedBody] = both;
	if (typeof pluginsBody !== "object" || pluginsBody === null || !("plugins" in pluginsBody)) {
		return "/";
	}
	const plugins = pluginsBody.plugins;
	if (!Array.isArray(plugins)) {
		return "/";
	}
	const manifest = plugins.find(
		(one: unknown): one is Record<string, unknown> =>
			typeof one === "object" &&
			one !== null &&
			"name" in one &&
			(one as Record<string, unknown>).name === plugin,
	);
	if (manifest !== undefined) {
		const contributes = manifest.contributes;
		const routes =
			typeof contributes === "object" && contributes !== null && "routes" in contributes
				? (contributes as Record<string, unknown>).routes
				: undefined;
		const routeList = Array.isArray(routes)
			? routes.filter((one: unknown): one is string => typeof one === "string")
			: [];
		const matched = matchRoute(routeList, rest);
		if (matched !== null) {
			return matched.route.includes("$") ? "/" : here;
		}
	}
	if (
		typeof generatedBody === "object" &&
		generatedBody !== null &&
		"plugins" in generatedBody &&
		Array.isArray(generatedBody.plugins) &&
		generatedBody.plugins.some(
			(one: unknown) =>
				typeof one === "object" &&
				one !== null &&
				"name" in one &&
				(one as Record<string, unknown>).name === plugin,
		)
	) {
		return here;
	}
	return "/";
}
