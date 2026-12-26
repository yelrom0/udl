import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { answerConfirmation, confirmations } from "../stores/confirmation";
import { PasskeySetup } from "./PasskeySetup";
import { usePeople } from "./store";
import { createPasskey } from "./webauthn";

vi.mock("./webauthn", () => ({
	createPasskey: vi.fn(),
	passkeysSupported: () => true,
}));

function answer(status: number, body: unknown): Response {
	return new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});
}

beforeEach(() => {
	vi.clearAllMocks();
	confirmations.setState({ asked: [] });
	usePeople.setState({ hubAdmin: true });
	vi.mocked(createPasskey).mockResolvedValue({
		kind: "ok",
		credential: { id: "credential" },
	});
});

describe("a hub admin whose sign-in is older than ten minutes", () => {
	it("confirms it's them for the key and goes on with the setup", async () => {
		let optionsCalls = 0;
		const verified = vi.fn();
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
				const path = new URL(
					typeof input === "string" ? input : input instanceof URL ? input.href : input.url,
					"http://localhost",
				).pathname;
				if (path === "/auth/passkeys/register/options") {
					optionsCalls += 1;
					return optionsCalls === 1
						? answer(403, { code: "confirmation_required", message: "Confirm it's you" })
						: answer(200, { challenge: "x" });
				}
				if (path === "/auth/passkeys/register/verify") {
					verified(JSON.parse(String(init?.body)));
					return answer(200, { id: "credential", name: "Bob's YubiKey" });
				}
				return answer(404, { message: "no" });
			}),
		);
		render(<PasskeySetup handle="bob" />);
		fireEvent.click(screen.getByRole("button", { name: "Set up a security key" }));
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(1));
		answerConfirmation(true);
		await waitFor(() => expect(verified).toHaveBeenCalledTimes(1));
		expect(optionsCalls).toBe(2);
		expect(screen.getByRole("status").textContent).toContain("set up for bob");
	});

	it("confirms it's them for the reset link and shows it", async () => {
		let resetCalls = 0;
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				const path = new URL(
					typeof input === "string" ? input : input instanceof URL ? input.href : input.url,
					"http://localhost",
				).pathname;
				if (path === "/hub/users/bob/reset-sign-in") {
					resetCalls += 1;
					return resetCalls === 1
						? answer(403, { code: "confirmation_required", message: "Confirm it's you" })
						: answer(200, { link: "https://udl.example.com/ui/reset#secret" });
				}
				return answer(404, { message: "no" });
			}),
		);
		render(<PasskeySetup handle="bob" />);
		fireEvent.click(screen.getByRole("button", { name: "Make a reset link" }));
		await waitFor(() => expect(confirmations.getState().asked.length).toBe(1));
		answerConfirmation(true);
		expect(await screen.findByText("https://udl.example.com/ui/reset#secret")).toBeTruthy();
		expect(resetCalls).toBe(2);
	});
});
