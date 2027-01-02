/**
 * The icons the shell draws, by the name a manifest gives (`message-square`): a handful of
 * lucide's paths, inline, so the shell needs no icon package of its own. A name the shell does
 * not have draws nothing — a plugin's icon is a hint, never the button's meaning.
 */

import type { ReactElement } from "react";

/** Each icon's own path, in lucide's 24 × 24 grid. */
const PATHS: Readonly<Record<string, string>> = {
	// (lucide's `message-square`.)
	"message-square": "M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z",
	// (lucide's `panel-right`.)
	"panel-right": "M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4M10 9l-3 3 3 3M4 3h4v18H4z",
	// (lucide's `terminal`.)
	terminal: "m4 17 6-6-6-6M12 19h8",
	// (lucide's `circle-help`.)
	"circle-help":
		"M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0zM9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3M12 17h.01",
	// (lucide's `shield`.)
	shield:
		"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z",
	// (lucide's `pencil`.)
	pencil: "M17 3a2.828 2.828 0 1 1 4 4L7.5 20.5 2 22l1.5-5.5Zm-2 2 4 4",
	// (lucide's `menu`.)
	menu: "M4 5h16M4 12h16M4 19h16",
	// (lucide's `log-out`.)
	"log-out": "M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9",
};

/** `name`'s icon (`null` when the shell does not have it). */
export function Icon({
	name,
	className,
}: {
	readonly name?: string | undefined;
	readonly className?: string | undefined;
}): ReactElement | null {
	const path = name === undefined ? undefined : PATHS[name];
	if (path === undefined) {
		return null;
	}
	return (
		<svg
			aria-hidden="true"
			viewBox="0 0 24 24"
			fill="none"
			stroke="currentColor"
			strokeWidth={2}
			strokeLinecap="round"
			strokeLinejoin="round"
			className={className}
		>
			<path d={path} />
		</svg>
	);
}
