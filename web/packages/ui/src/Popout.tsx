/**
 * The button that opens a panel in a window of its own. The page's own panel closes only when
 * the browser gave a window back, so a blocked pop-up never leaves the person with none.
 */

import type { ReactNode } from "react";

export interface PopoutProps {
	readonly onClick: () => void;
	readonly label?: string | undefined;
	readonly title?: string | undefined;
	readonly className?: string | undefined;
	readonly children?: ReactNode;
}

export function Popout({
	onClick,
	label = "Pop out",
	title = "Pop out",
	className = "btn btn-ghost btn-xs",
	children,
}: PopoutProps) {
	return (
		<button type="button" className={className} title={title} aria-label={label} onClick={onClick}>
			{children ?? label}
		</button>
	);
}
