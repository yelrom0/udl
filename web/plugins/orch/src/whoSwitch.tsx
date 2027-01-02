/** Mine or everybody's (45.42): the same two buttons on the inbox, To action and Q&A. */

import type { Who } from "./hooks";

export function WhoSwitch({
	shown,
	onChoose,
}: {
	/** Whose list is drawn: what was chosen, else what udl answered with. */
	readonly shown: string;
	onChoose(who: Who): void;
}) {
	return (
		<div className="flex gap-1">
			{WHOSE.map(([who, label]) => (
				<button
					aria-pressed={shown === who}
					className="btn btn-xs btn-ghost"
					key={who}
					onClick={() => onChoose(who)}
					type="button"
				>
					{label}
				</button>
			))}
		</div>
	);
}

const WHOSE: readonly (readonly [Who, string])[] = [
	["me", "Mine"],
	["all", "All"],
];
