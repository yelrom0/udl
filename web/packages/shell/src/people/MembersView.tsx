/**
 * -----------------
 * - MembersView.tsx -
 * -----------------
 *
 * The Members and People results with a way for a hub admin to set up a security key for
 * somebody (57.9): the same people, each with a link to the security-key page.
 */

import type { JsonObject, JsonValue, ResultViewProps } from "@udl/ui-sdk";
import { usePeople } from "./store";

interface Person {
	readonly handle: string;
	readonly display_name?: string;
	readonly role?: string | null;
	readonly status?: string | null;
}

function isObject(value: JsonValue): value is JsonObject {
	return typeof value === "object" && value !== null && !Array.isArray(value);
}

function personOf(value: JsonValue): Person | null {
	if (!isObject(value) || typeof value.handle !== "string") {
		return null;
	}
	return {
		handle: value.handle,
		...(typeof value.display_name === "string" ? { display_name: value.display_name } : {}),
		...(typeof value.role === "string" ? { role: value.role } : {}),
		...(typeof value.status === "string" ? { status: value.status } : {}),
	};
}

function peopleOf(value: JsonValue): readonly Person[] {
	if (!isObject(value)) {
		return [];
	}
	if (Array.isArray(value.users)) {
		return value.users.map(personOf).filter((one): one is Person => one !== null);
	}
	const one = personOf(value);
	return one === null ? [] : [one];
}

export function MembersView({ operation, value }: ResultViewProps) {
	const hubAdmin = usePeople((people) => people.hubAdmin);
	const people = peopleOf(value);
	if (people.length === 0) {
		return <p className="text-sm opacity-70">Nobody here.</p>;
	}
	return (
		<table className="table table-sm">
			<thead>
				<tr>
					<th>Person</th>
					<th>Role</th>
					{hubAdmin && <th>Security key</th>}
				</tr>
			</thead>
			<tbody>
				{people.map((one) => (
					<tr key={one.handle}>
						<td>
							<span className="font-medium">{one.display_name ?? one.handle}</span>
							{one.display_name !== undefined && one.display_name !== one.handle && (
								<span className="ml-2 font-mono text-xs opacity-70">{one.handle}</span>
							)}
						</td>
						<td>{one.role ?? ""}</td>
						{hubAdmin && (
							<td>
								<a href={`/ui/security-key/${encodeURIComponent(one.handle)}`} className="link">
									{operation.name === "get_user"
										? `Set up a security key for ${one.handle}`
										: "Set up a security key"}
								</a>
							</td>
						)}
					</tr>
				))}
			</tbody>
		</table>
	);
}
