/**
 * -------------------------
 * - MembersRowActions.tsx -
 * -------------------------
 *
 * What a hub admin may do with one person in a members or people list (57.9): set up a
 * security key for an active account. A disabled or removed account has no link.
 */

import type { RowActionsProps } from "@udl/ui-sdk";
import { usePeople } from "./store";

export function MembersRowActions({ operation, row }: RowActionsProps) {
	const hubAdmin = usePeople((people) => people.hubAdmin);
	if (!hubAdmin || row.status !== "active") {
		return null;
	}
	const handle = typeof row.handle === "string" ? row.handle : null;
	if (handle === null) {
		return null;
	}
	const prefix = /^(\/ui(?:\/w\/[^/]+)?)(?:\/|$)/.exec(window.location.pathname)?.[1] ?? "/ui";
	return (
		<a href={`${prefix}/security-key/${encodeURIComponent(handle)}`} className="link">
			{operation.name === "get_user"
				? `Set up a security key for ${handle}`
				: "Set up a security key"}
		</a>
	);
}
