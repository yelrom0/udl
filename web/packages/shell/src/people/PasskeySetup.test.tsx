import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { api } from "../api";
import { registerPasskeyOptions, verifyPasskeyRegistration } from "./api";
import { PasskeySetup } from "./PasskeySetup";
import { usePeople } from "./store";
import { createPasskey } from "./webauthn";

vi.mock("./api", () => ({
	registerPasskeyOptions: vi.fn(),
	verifyPasskeyRegistration: vi.fn(),
}));
vi.mock("../api", () => ({ api: { callNamed: vi.fn() } }));
vi.mock("./webauthn", () => ({
	createPasskey: vi.fn(),
	passkeysSupported: () => true,
}));

beforeEach(() => {
	vi.clearAllMocks();
	usePeople.setState({ hubAdmin: true });
	vi.mocked(registerPasskeyOptions).mockResolvedValue({ challenge: "x" });
	vi.mocked(verifyPasskeyRegistration).mockResolvedValue();
	vi.mocked(api.callNamed).mockResolvedValue({
		link: "https://udl.example.com/ui/reset#secret",
	});
});

describe("setting up a security key for somebody", () => {
	it("shows the page only to a hub admin", () => {
		usePeople.setState({ hubAdmin: false });
		render(<PasskeySetup handle="bob" />);
		expect(screen.getByText(/Only a hub admin/)).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Set up a security key" })).toBeNull();
	});

	it("explains what the key means and sets one up with a cross-platform request", async () => {
		vi.mocked(createPasskey).mockResolvedValue({
			kind: "ok",
			credential: { id: "credential" },
		});
		render(<PasskeySetup handle="bob" />);
		expect(screen.getByText(/Whoever holds this key and knows its PIN/)).toBeTruthy();
		expect(screen.getByText(/asks for a PIN/)).toBeTruthy();
		expect(screen.getByText(/reset link is the better way/)).toBeTruthy();
		fireEvent.change(screen.getByLabelText("What is this key called?"), {
			target: { value: "Bob's YubiKey" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Set up a security key" }));
		await waitFor(() =>
			expect(verifyPasskeyRegistration).toHaveBeenCalledWith(
				"bob",
				{ id: "credential" },
				"Bob's YubiKey",
			),
		);
		expect(createPasskey).toHaveBeenCalledWith({ challenge: "x" }, { securityKey: true });
		expect(screen.getByRole("status").textContent).toContain("set up for bob");
	});

	it("says when the dialog was cancelled and when the key is already registered", async () => {
		vi.mocked(createPasskey).mockResolvedValue({ kind: "cancelled" });
		render(<PasskeySetup handle="bob" />);
		fireEvent.click(screen.getByRole("button", { name: "Set up a security key" }));
		expect((await screen.findByRole("status")).textContent).toContain("cancelled");
		vi.mocked(createPasskey).mockRejectedValue(
			new Error("This device already has a passkey here. Use it to sign in, or remove it first."),
		);
		fireEvent.click(screen.getByRole("button", { name: "Set up a security key" }));
		expect((await screen.findByRole("alert")).textContent).toContain("already has a passkey");
	});

	it("offers a reset link when the person is not in the same place", async () => {
		render(<PasskeySetup handle="bob" />);
		expect(
			screen.getByText(/Opening a reset link ends all their sessions and removes their old ways/),
		).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Make a reset link" }));
		await waitFor(() =>
			expect(api.callNamed).toHaveBeenCalledWith("reset_sign_in", undefined, { user: "bob" }),
		);
		expect(await screen.findByText("https://udl.example.com/ui/reset#secret")).toBeTruthy();
	});
});
