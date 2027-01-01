/**
 * How this person types in udl's text boxes (45.47): as in any other page, or with Vim's or
 * Emacs' keys. Under the choice it says what the mode does, and what it can't do here.
 */

import { hasKeyboard, type Typing, typingOf } from "@udl/ui";
import { usePreferences } from "../stores/preferences";
import { chooseTyping } from "../stores/typing";

const LABELS = { normal: "Normal", vim: "Vim", emacs: "Emacs" } as const satisfies Record<
	Typing,
	string
>;

const SAID = {
	normal: "Text boxes work as on any other page.",
	vim: "Text boxes with more than one line open in Insert mode. Escape goes to Normal mode, :w sends and :q leaves the box.",
	emacs:
		"In text boxes with more than one line, C-x C-s sends. Chrome on Windows and Linux keeps Ctrl+W, Ctrl+N and Ctrl+T for itself: use Alt+W to copy, and the arrow keys to move.",
} as const satisfies Record<Typing, string>;

export function TypingSelect() {
	const mode = typingOf(usePreferences((state) => state.values.typing));
	return (
		<div className="flex flex-col gap-2 text-sm">
			<label className="flex flex-col gap-1">
				<span>Typing mode</span>
				<select
					className="select select-sm"
					value={mode}
					onChange={(event) => void chooseTyping(typingOf({ mode: event.target.value }))}
				>
					{Object.entries(LABELS).map(([value, label]) => (
						<option key={value} value={value}>
							{label}
						</option>
					))}
				</select>
			</label>
			<p className="opacity-80">{SAID[mode]}</p>
			{hasKeyboard() ? null : (
				<p className="opacity-80">
					This device has no keyboard, so udl types normally here. The mode works on your computers.
				</p>
			)}
		</div>
	);
}
