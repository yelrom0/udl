/** Who a question or a to-do is for, in words (45.55). udl sends an address (`humans`,
 * `user:<name>`, an agent's name, `role:<name>` or `group:<name>`), whether that is the one who
 * reads it, and whether whoever it was for is gone, which makes it everybody's again. */

/** What udl says of an item beside its address. */
export interface ForWhom {
	readonly for_me: boolean;
	readonly returned: boolean;
}

/** `address`, as a person would say it. */
export function whom(address: string): string {
	if (address === "" || address === "humans") {
		return "anyone";
	}
	if (address.startsWith("user:")) {
		return address.slice("user:".length);
	}
	return address.replace(/^(role|group):/, "$1 ");
}

/** Who an item is for, in the line that says so. */
export function forWhom(address: string, { for_me, returned }: ForWhom): string {
	if (returned) {
		return `for anyone: ${whom(address)} isn't here any more`;
	}
	return for_me && address.startsWith("user:") ? "for you" : `for ${whom(address)}`;
}
