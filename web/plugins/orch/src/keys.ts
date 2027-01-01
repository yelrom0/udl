/** Sets of keys as a page's state holds them: a change is a new set. */

/** `was` with `key` in it. */
export function withKey(was: ReadonlySet<string>, key: string): ReadonlySet<string> {
	return new Set(was).add(key);
}

/** `was` without `key`. */
export function withoutKey(was: ReadonlySet<string>, key: string): ReadonlySet<string> {
	const left = new Set(was);
	left.delete(key);
	return left;
}
