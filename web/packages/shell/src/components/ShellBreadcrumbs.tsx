/**
 * The shell's own pages' breadcrumb (45.14), above the heading, with the way back to the page
 * before when it is not on the trail. A plugin's own page draws its own; a generated plugin page
 * has its own trail in `PluginPage`.
 */

import { Breadcrumbs } from "@udl/ui-sdk/react";
import { shellTrail } from "../plugins/trails";
import { crumbHref, wayBack } from "../stores/visited";
import { basePath } from "../workspace";

export function ShellBreadcrumbs({ path }: { readonly path: string }) {
	const trail = shellTrail(path);
	if (trail === null || trail.crumbs.length === 0) {
		return null;
	}
	const base = basePath();
	const crumbs = trail.crumbs.map((crumb) => ({
		label: crumb.label,
		href: crumb.href === undefined ? undefined : `${base}${crumb.href}`,
	}));
	const back = wayBack(crumbs);
	return (
		<Breadcrumbs
			back={back}
			crumbs={crumbs.map((crumb) =>
				crumb.href === undefined ? crumb : { ...crumb, href: crumbHref(crumb.href) },
			)}
		/>
	);
}
