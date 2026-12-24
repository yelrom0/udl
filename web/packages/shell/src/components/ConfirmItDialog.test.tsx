/**
 * "Confirm it's you": a guarded action's dialog asks with the account's own ways (password and
 * second factor, or a passkey), reports a wrong password in place, and Cancel returns focus.
 */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { askConfirmation, confirmations } from "../stores/confirmation";
import { ConfirmHost } from "./ConfirmHost";

interface Call {
	readonly path: string;
	readonly body: unknown;
}

function answer(status: number, body: unknown): Response {
	return new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});
}

function serve(handler: (path: string, body: unknown) => Response | Promise<Response>): Call[] {
	const calls: Call[] = [];
	vi.stubGlobal(
		"fetch",
		vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			const path = typeof input === "string" ? input : input.toString();
			const body: unknown = init?.body ? JSON.parse(String(init.body)) : undefined;
			calls.push({ path, body });
			return await handler(path, body);
		}),
	);
	return calls;
}

beforeEach(() => {
	confirmations.setState({ asked: [] });
	vi.unstubAllGlobals();
});

describe("Confirm it's you", () => {
	it("confirms with the password and the second factor", async () => {
		const calls = serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: true, passkeys: [], passkey: null });
			}
			if (path === "/auth/account/confirm") {
				return answer(200, { confirmed: true });
			}
			return answer(200, {});
		});
		const said = askConfirmation("Removing this passkey signs you out.");
		render(<ConfirmHost />);

		expect(await screen.findByText("Confirm it's you")).toBeTruthy();
		expect(screen.getByText("Removing this passkey signs you out.")).toBeTruthy();
		fireEvent.change(await screen.findByLabelText("Password"), {
			target: { value: "secret" },
		});
		fireEvent.change(screen.getByLabelText("Second-factor code"), {
			target: { value: "123456" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Confirm" }));

		await expect(said).resolves.toBe(true);
		expect(calls.find((call) => call.path === "/auth/account/confirm")?.body).toEqual({
			password: "secret",
			code: "123456",
		});
	});

	it("shows a wrong password and lets the person try again", async () => {
		let tries = 0;
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			if (path === "/auth/account/confirm") {
				tries += 1;
				return tries === 1
					? answer(401, { code: "unauthorized", message: "That password is not right" })
					: answer(200, { confirmed: true });
			}
			return answer(200, {});
		});
		const said = askConfirmation(null);
		render(<ConfirmHost />);
		fireEvent.change(await screen.findByLabelText("Password"), {
			target: { value: "wrong" },
		});
		fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
		expect((await screen.findByRole("alert")).textContent).toContain("That password is not right");

		fireEvent.change(screen.getByLabelText("Password"), { target: { value: "right" } });
		fireEvent.submit(screen.getByLabelText("Password").closest("form") as HTMLFormElement);
		await expect(said).resolves.toBe(true);
	});

	it("cancels and puts the focus back on the button that asked", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			return answer(200, {});
		});
		let said: Promise<boolean> | null = null;
		render(
			<>
				<button
					type="button"
					onClick={() => {
						said = askConfirmation(null);
					}}
				>
					Remove passkey
				</button>
				<ConfirmHost />
			</>,
		);
		const button = screen.getByRole("button", { name: "Remove passkey" });
		button.focus();
		fireEvent.click(button);
		expect(await screen.findByText("Confirm it's you")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Cancel" }));
		await waitFor(() => expect(screen.queryByText("Confirm it's you")).toBeNull());
		await expect(said).resolves.toBe(false);
		expect(document.activeElement).toBe(button);
	});

	it("confirms with a passkey", async () => {
		class FakeCredential {
			toJSON() {
				return { id: "cred-1", type: "public-key" };
			}
		}
		class FakePublicKeyCredential {}
		Object.defineProperty(FakePublicKeyCredential, "parseRequestOptionsFromJSON", {
			value: (options: unknown) => options,
		});
		Object.defineProperty(window, "PublicKeyCredential", {
			value: FakePublicKeyCredential,
			configurable: true,
		});
		Object.defineProperty(navigator, "credentials", {
			value: { get: vi.fn(async () => new FakeCredential()), create: vi.fn() },
			configurable: true,
		});
		const calls = serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, {
					password: false,
					totp: false,
					passkeys: [
						{
							id: "p1",
							credential_id: "cred-1",
							name: "Laptop",
							transports: [],
							rp_id: "localhost",
							sign_count: 0,
							created_at: "2026-01-01T00:00:00Z",
							last_used_at: null,
						},
					],
					passkey: { challenge: "x", rpId: "localhost", allowCredentials: [] },
				});
			}
			if (path === "/auth/account/confirm") {
				return answer(200, { confirmed: true });
			}
			return answer(200, {});
		});
		const said = askConfirmation(null);
		render(<ConfirmHost />);
		fireEvent.click(await screen.findByRole("button", { name: "Use a passkey" }));
		await expect(said).resolves.toBe(true);
		expect(calls.find((call) => call.path === "/auth/account/confirm")?.body).toEqual({
			credential: { id: "cred-1", type: "public-key" },
		});
	});
	it("answers every request waiting at once with one confirmation", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			if (path === "/auth/account/confirm") {
				return answer(200, { confirmed: true });
			}
			return answer(200, {});
		});
		const first = askConfirmation("Change the password?");
		const second = askConfirmation("Change the password?");
		render(<ConfirmHost />);
		expect(screen.getAllByText("Confirm it's you")).toHaveLength(1);
		fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "secret" } });
		fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
		await expect(Promise.all([first, second])).resolves.toEqual([true, true]);
	});

	it("refuses every request waiting at once when cancelled", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			return answer(200, {});
		});
		const first = askConfirmation(null);
		const second = askConfirmation(null);
		render(<ConfirmHost />);
		expect(screen.getAllByText("Confirm it's you")).toHaveLength(1);
		fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
		await expect(Promise.all([first, second])).resolves.toEqual([false, false]);
	});

	it("shows the error and Try again when the options cannot be fetched", async () => {
		let tries = 0;
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				tries += 1;
				return tries === 1
					? answer(500, { code: "server_busy", message: "udl is busy" })
					: answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			return answer(200, {});
		});
		void askConfirmation(null);
		render(<ConfirmHost />);
		expect((await screen.findByRole("alert")).textContent).toContain("udl is busy");
		expect(screen.queryByText("Loading ways to confirm…")).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Try again" }));
		expect(await screen.findByLabelText("Password")).toBeTruthy();
		expect(tries).toBe(2);
	});

	it("cancels on Escape and keeps Tab inside the dialog", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			return answer(200, {});
		});
		const said = askConfirmation(null);
		render(<ConfirmHost />);
		const password = await screen.findByLabelText("Password");
		const confirm = screen.getByRole("button", { name: "Confirm" });
		const cancel = screen.getByRole("button", { name: "Cancel" });
		confirm.focus();
		fireEvent.keyDown(confirm, { key: "Tab" });
		expect(document.activeElement).toBe(password);
		password.focus();
		fireEvent.keyDown(password, { key: "Tab", shiftKey: true });
		expect(document.activeElement).toBe(confirm);
		cancel.focus();
		fireEvent.keyDown(cancel, { key: "Escape" });
		await expect(said).resolves.toBe(false);
		expect(confirm).toBeTruthy();
	});

	it("focuses Use a passkey when the account has only passkeys", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, {
					password: false,
					totp: false,
					passkeys: [
						{
							id: "p1",
							credential_id: "cred-1",
							name: "Laptop",
							transports: [],
							rp_id: "localhost",
							sign_count: 0,
							created_at: "2026-01-01T00:00:00Z",
							last_used_at: null,
						},
					],
					passkey: { challenge: "x", rpId: "localhost", allowCredentials: [] },
				});
			}
			return answer(200, {});
		});
		void askConfirmation(null);
		render(<ConfirmHost />);
		const button = await screen.findByRole("button", { name: "Use a passkey" });
		await waitFor(() => expect(document.activeElement).toBe(button));
	});
	it("answers every request waiting at once with one confirmation", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			if (path === "/auth/account/confirm") {
				return answer(200, { confirmed: true });
			}
			return answer(200, {});
		});
		const first = askConfirmation("Change the password?");
		const second = askConfirmation("Change the password?");
		render(<ConfirmHost />);
		expect(screen.getAllByText("Confirm it's you")).toHaveLength(1);
		fireEvent.change(await screen.findByLabelText("Password"), { target: { value: "secret" } });
		fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
		await expect(Promise.all([first, second])).resolves.toEqual([true, true]);
	});

	it("refuses every request waiting at once when cancelled", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			return answer(200, {});
		});
		const first = askConfirmation(null);
		const second = askConfirmation(null);
		render(<ConfirmHost />);
		expect(screen.getAllByText("Confirm it's you")).toHaveLength(1);
		fireEvent.click(await screen.findByRole("button", { name: "Cancel" }));
		await expect(Promise.all([first, second])).resolves.toEqual([false, false]);
	});

	it("shows the error and Try again when the options cannot be fetched", async () => {
		let tries = 0;
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				tries += 1;
				return tries === 1
					? answer(500, { code: "server_busy", message: "udl is busy" })
					: answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			return answer(200, {});
		});
		void askConfirmation(null);
		render(<ConfirmHost />);
		expect((await screen.findByRole("alert")).textContent).toContain("udl is busy");
		expect(screen.queryByText("Loading ways to confirm…")).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Try again" }));
		expect(await screen.findByLabelText("Password")).toBeTruthy();
		expect(tries).toBe(2);
	});

	it("cancels on Escape and keeps Tab inside the dialog", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, { password: true, totp: false, passkeys: [], passkey: null });
			}
			return answer(200, {});
		});
		const said = askConfirmation(null);
		render(<ConfirmHost />);
		const password = await screen.findByLabelText("Password");
		const confirm = screen.getByRole("button", { name: "Confirm" });
		const cancel = screen.getByRole("button", { name: "Cancel" });
		confirm.focus();
		fireEvent.keyDown(confirm, { key: "Tab" });
		expect(document.activeElement).toBe(password);
		password.focus();
		fireEvent.keyDown(password, { key: "Tab", shiftKey: true });
		expect(document.activeElement).toBe(confirm);
		cancel.focus();
		fireEvent.keyDown(cancel, { key: "Escape" });
		await expect(said).resolves.toBe(false);
		expect(confirm).toBeTruthy();
	});

	it("focuses Use a passkey when the account has only passkeys", async () => {
		serve((path) => {
			if (path === "/auth/account/confirm/options") {
				return answer(200, {
					password: false,
					totp: false,
					passkeys: [
						{
							id: "p1",
							credential_id: "cred-1",
							name: "Laptop",
							transports: [],
							rp_id: "localhost",
							sign_count: 0,
							created_at: "2026-01-01T00:00:00Z",
							last_used_at: null,
						},
					],
					passkey: { challenge: "x", rpId: "localhost", allowCredentials: [] },
				});
			}
			return answer(200, {});
		});
		void askConfirmation(null);
		render(<ConfirmHost />);
		const button = await screen.findByRole("button", { name: "Use a passkey" });
		await waitFor(() => expect(document.activeElement).toBe(button));
	});

	it("fetches a new passkey challenge after a failed try", async () => {
		class FakeCredential {
			toJSON() {
				return { id: "cred-1", type: "public-key" };
			}
		}
		class FakePublicKeyCredential {}
		Object.defineProperty(FakePublicKeyCredential, "parseRequestOptionsFromJSON", {
			value: (options: unknown) => options,
		});
		Object.defineProperty(window, "PublicKeyCredential", {
			value: FakePublicKeyCredential,
			configurable: true,
		});
		const get = vi.fn(async () => new FakeCredential());
		Object.defineProperty(navigator, "credentials", {
			value: { get, create: vi.fn() },
			configurable: true,
		});
		let optionTries = 0;
		let confirmTries = 0;
		const second = { release: null as (() => void) | null };
		const calls = serve((path) => {
			if (path === "/auth/account/confirm/options") {
				optionTries += 1;
				if (optionTries === 2) {
					return new Promise<Response>((resolve) => {
						second.release = () =>
							resolve(
								answer(200, {
									password: false,
									totp: false,
									passkeys: [
										{
											id: "p1",
											credential_id: "cred-1",
											name: "Laptop",
											transports: [],
											rp_id: "localhost",
											sign_count: 0,
											created_at: "2026-01-01T00:00:00Z",
											last_used_at: null,
										},
									],
									passkey: {
										challenge: "challenge-2",
										rpId: "localhost",
										allowCredentials: [],
									},
								}),
							);
					});
				}
				return answer(200, {
					password: false,
					totp: false,
					passkeys: [
						{
							id: "p1",
							credential_id: "cred-1",
							name: "Laptop",
							transports: [],
							rp_id: "localhost",
							sign_count: 0,
							created_at: "2026-01-01T00:00:00Z",
							last_used_at: null,
						},
					],
					passkey: {
						challenge: `challenge-${optionTries}`,
						rpId: "localhost",
						allowCredentials: [],
					},
				});
			}
			if (path === "/auth/account/confirm") {
				confirmTries += 1;
				return confirmTries === 1
					? answer(401, { code: "unauthorized", message: "That passkey was not accepted" })
					: answer(200, { confirmed: true });
			}
			return answer(200, {});
		});
		const said = askConfirmation(null);
		render(<ConfirmHost />);
		fireEvent.click(await screen.findByRole("button", { name: "Use a passkey" }));
		expect((await screen.findByRole("alert")).textContent).toContain(
			"That passkey was not accepted",
		);
		await waitFor(() => expect(optionTries).toBe(2));
		const retry = screen.getByRole("button", { name: "Use a passkey" }) as HTMLButtonElement;
		expect(retry.disabled).toBe(true);
		second.release?.();
		await waitFor(() => expect(retry.disabled).toBe(false));
		fireEvent.click(retry);
		await expect(said).resolves.toBe(true);
		expect(get).toHaveBeenCalledTimes(2);
		expect(calls.filter((call) => call.path === "/auth/account/confirm/options")).toHaveLength(2);
	});
});
