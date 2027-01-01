/**
 * What `u` takes back with Vim's keys (45.47). In Vim one command is one step: `ciw` and the new
 * word together, and everything that is typed between entering and leaving Insert mode.
 * CodeMirror's own history makes steps by time and place instead.
 */

import { history } from "@codemirror/commands";
import { EditorState, type Extension, Transaction } from "@codemirror/state";
import { EditorView, keymap } from "@codemirror/view";

// (About 30 years: longer than a box is open, so time never ends a step. It is shorter than the
// time since 1970, which is what the history counts for a step it has closed itself.)
const NEVER = 1e12;

/** A plain new line, as in a textarea. (CodeMirror's own counts as a step of its own.) */
function newLine(view: EditorView): boolean {
	if (view.state.readOnly) {
		return false;
	}
	view.dispatch(view.state.replaceSelection("\n"), {
		userEvent: "input.type",
		scrollIntoView: true,
	});
	return true;
}

/** Undo by Vim's commands. `inserting` says whether an editor is in Insert mode now. */
export function vimUndo(inserting: (view: EditorView) => boolean): Extension {
	// The command that is being typed, and the one that made the last change.
	let command = 0;
	let changed = -1;
	return [
		history({ newGroupDelay: NEVER, joinToEvent: () => command === changed }),
		// (Moving the caret isn't a step: between `ciw` and the new word it would part the two.)
		EditorState.transactionExtender.of((one) =>
			one.docChanged ? null : { annotations: Transaction.addToHistory.of(false) },
		),
		EditorView.domEventObservers({
			keydown: (_event, view) => {
				if (!inserting(view)) {
					command += 1;
				}
			},
		}),
		EditorView.updateListener.of((update) => {
			if (update.docChanged) {
				changed = command;
			} else if (update.transactions.some((one) => one.isUserEvent("select"))) {
				// (The caret was put somewhere else while typing: what comes next is a new step.)
				command += 1;
			}
		}),
		keymap.of([{ key: "Enter", run: newLine, shift: newLine }]),
	];
}
