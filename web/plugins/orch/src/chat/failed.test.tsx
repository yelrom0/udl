/** Why a chat failed, and how to go on (45.64): before, a chat that never ran said nothing. */

import { fireEvent, render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Failed, lastSaid, whyFailed } from "./failed";

const LOST = "[Errno 2] No such file or directory: 'claude'";

describe("whyFailed", () => {
	it.each([
		[LOST, "local", "claude isn't installed on udl's own machine.", true],
		[LOST, "studio", "claude isn't installed on studio.", true],
		["codex is not installed there: not found", "studio", "codex isn't installed on studio.", true],
		["codex is not installed", "local", "codex isn't installed on udl's own machine.", true],
		["exit code 1", "local", "The chat stopped because of an error.", false],
		["", "local", "The chat stopped, and its program didn't say why.", false],
	])("says %j on %s in plain words", (last_error, host, says, missing) => {
		expect(whyFailed({ last_error, host })).toEqual({ says, detail: last_error, missing });
	});

	it("does not take a missing file of the chat's own work for a missing program", () => {
		const last_error = "[Errno 2] No such file or directory: '/work/udl/notes.md'";
		expect(whyFailed({ last_error, host: "local" }).missing).toBe(false);
	});
});

describe("lastSaid", () => {
	it("gives the last thing the person said, and nothing when they said nothing", () => {
		const said = (kind: string, text: string) => ({ kind, text });
		expect(
			lastSaid([said("said", "one"), said("said", "two"), said("text_delta", "an answer")]),
		).toBe("two");
		expect(lastSaid([said("text_delta", "an answer")])).toBe("");
	});
});

describe("<Failed>", () => {
	it("says why, keeps the technical text under Details, and goes on", () => {
		const onAgain = vi.fn();
		render(
			<Failed
				again="Send again"
				chat={{ last_error: LOST, host: "studio" }}
				hint="Choose another model."
				onAgain={onAgain}
			/>,
		);

		const alert = screen.getByRole("alert");
		expect(alert.textContent).toContain("claude isn't installed on studio.");
		expect(alert.textContent).toContain("Choose another model.");
		expect(screen.getByText("Details").closest("details")?.textContent).toContain(LOST);
		fireEvent.click(screen.getByRole("button", { name: "Send again" }));
		expect(onAgain).toHaveBeenCalledOnce();
	});

	it("has no Details when there is nothing to show, and no button when nothing was said", () => {
		render(<Failed again="Send again" chat={{ last_error: "", host: "local" }} />);

		expect(screen.queryByText("Details")).toBeNull();
		expect(screen.queryByRole("button")).toBeNull();
	});
});
