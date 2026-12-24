/**
 * "Confirm it's you": when fetching its ways fails with a cancelled confirmation, the dialog
 * shows no empty alert.
 */

import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { askConfirmation, ConfirmationCancelled, confirmations } from "../stores/confirmation";
import { ConfirmHost } from "./ConfirmHost";

vi.mock("../people/api", async (importOriginal) => {
	const actual = await importOriginal<typeof import("../people/api")>();
	const { ConfirmationCancelled: Cancelled } = await import("../stores/confirmation");
	return {
		...actual,
		getConfirmOptions: async () => {
			throw new Cancelled();
		},
	};
});

describe("Confirm it's you with a cancelled confirmation", () => {
	it("shows no empty alert when fetching the ways to confirm is cancelled", async () => {
		confirmations.setState({ asked: [] });
		void askConfirmation(null);
		render(<ConfirmHost />);
		expect(await screen.findByText("Loading ways to confirm…")).toBeTruthy();
		expect(screen.queryByRole("alert")).toBeNull();
		expect(new ConfirmationCancelled()).toBeInstanceOf(ConfirmationCancelled);
	});
});
