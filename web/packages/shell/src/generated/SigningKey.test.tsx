import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { FakeUdl } from "@udl/api/testing";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { ConfirmHost } from "../components/ConfirmHost";
import { answerConfirmation, confirmations } from "../stores/confirmation";
import { confirms } from "../stores/confirms";
import { SigningKey } from "./SigningKey";

const KEY = {
	public_key: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample",
	made_at: "2026-01-01T00:00:00Z",
	steps: ["GitHub → Settings → SSH and GPG keys → New SSH key", "Choose Signing Key"],
};
const NONE = { public_key: null, made_at: null, steps: [] };

function draw(fake: FakeUdl) {
	render(
		<>
			<SigningKey account="github:work" api={fake.api()} />
			<ConfirmHost />
		</>,
	);
}

function open() {
	fireEvent.click(screen.getByText("Signing key"));
}

beforeEach(() => {
	confirms.setState({ asked: [] });
});

describe("an account's signing key", () => {
	it("reads only when it is opened", async () => {
		const fake = new FakeUdl();
		let calls = 0;
		fake.handle("github_signing_key", () => {
			calls += 1;
			return KEY;
		});
		draw(fake);
		expect(calls).toBe(0);
		open();
		expect(await screen.findByDisplayValue(KEY.public_key)).toBeDefined();
		expect(calls).toBe(1);
	});

	it("shows a failed read's text, no spinner, and retries on opening again", async () => {
		const fake = new FakeUdl();
		let fail = true;
		fake.handle("github_signing_key", () => {
			if (fail) {
				throw new Error("the store is locked");
			}
			return NONE;
		});
		draw(fake);
		open();
		expect(await screen.findByRole("alert")).toHaveProperty(
			"textContent",
			expect.stringContaining("the store is locked"),
		);
		expect(document.querySelector(".loading")).toBeNull();
		fail = false;
		open();
		open();
		expect(
			await screen.findByText(
				"udl can sign the commits its agents push, with a key that can do nothing else.",
			),
		).toBeDefined();
		expect(screen.queryByRole("alert")).toBeNull();
	});

	it("offers to make one when there is none", async () => {
		const fake = new FakeUdl();
		let current: { public_key: string | null; made_at: string | null; steps: string[] } = NONE;
		fake.handle("github_signing_key", () => current);
		fake.handle("github_make_signing_key", () => {
			current = KEY;
			return KEY;
		});
		draw(fake);
		open();
		expect(
			await screen.findByText(
				"udl can sign the commits its agents push, with a key that can do nothing else.",
			),
		).toBeDefined();
		fireEvent.click(screen.getByRole("button", { name: "Make a signing key" }));
		expect(await screen.findByDisplayValue(KEY.public_key)).toBeDefined();
	});

	it("shows the public key, when it was made and the steps, with copy, replace and remove", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		draw(fake);
		open();

		expect(await screen.findByDisplayValue(KEY.public_key)).toBeDefined();
		expect(screen.getByText(KEY.steps[0] ?? "")).toBeDefined();
		expect(screen.getByRole("button", { name: "Copy" })).toBeDefined();
		expect(screen.getByRole("button", { name: "Replace" })).toBeDefined();
		expect(screen.getByRole("button", { name: "Remove" })).toBeDefined();
		expect(screen.getByText(/Made/).querySelector("time")?.getAttribute("datetime")).toBe(
			KEY.made_at,
		);
		expect(screen.queryByText(KEY.made_at)).toBeNull();
	});

	it("copies the key and says so, and says how to copy by hand without a clipboard", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		const writeText = vi.fn().mockResolvedValue(undefined);
		Object.defineProperty(navigator, "clipboard", {
			value: { writeText },
			configurable: true,
		});
		draw(fake);
		open();
		fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
		expect(writeText).toHaveBeenCalledWith(KEY.public_key);
		expect(await screen.findByText("Copied")).toBeDefined();

		Object.defineProperty(navigator, "clipboard", { value: undefined, configurable: true });
		fireEvent.click(screen.getByRole("button", { name: "Copy" }));
		expect(await screen.findByText(/copy it by hand/i)).toBeDefined();
	});

	it("disables its buttons while a call runs", async () => {
		const fake = new FakeUdl();
		let finish: (value: typeof NONE) => void = () => {};
		fake.handle("github_signing_key", () => NONE);
		fake.handle(
			"github_make_signing_key",
			() =>
				new Promise<typeof NONE>((done) => {
					finish = done;
				}),
		);
		draw(fake);
		open();
		const button = await screen.findByRole("button", { name: "Make a signing key" });
		fireEvent.click(button);
		await waitFor(() => expect(button.hasAttribute("disabled")).toBe(true));
		finish(NONE);
	});

	it("shows a refusal as text", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		fake.handle("github_remove_signing_key", () => {
			throw new Error("Confirm it's you first");
		});
		draw(fake);
		open();

		fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(dialog.querySelector("button:last-child") as HTMLButtonElement);
		await waitFor(() => expect(screen.getByRole("alert")).toBeDefined());
		expect(screen.getByRole("alert").textContent).toContain("Confirm it's you first");
	});

	it("asks to confirm and makes the key again after a confirmation_required answer", async () => {
		const fake = new FakeUdl();
		let current: { public_key: string | null; made_at: string | null; steps: string[] } = NONE;
		let tries = 0;
		fake.handle("github_signing_key", () => current);
		fake.handle("github_make_signing_key", () => {
			tries += 1;
			if (tries === 1) {
				throw Object.assign(new Error("Confirm it's you"), {
					info: { code: "confirmation_required", message: "Confirm it's you" },
				});
			}
			current = KEY;
			return KEY;
		});
		confirmations.setState({ asked: [] });
		draw(fake);
		open();
		fireEvent.click(await screen.findByRole("button", { name: "Make a signing key" }));
		await waitFor(() => expect(confirmations.getState().asked).toHaveLength(1));
		answerConfirmation(true);
		expect(await screen.findByDisplayValue(KEY.public_key)).toBeDefined();
		expect(tries).toBe(2);
	});

	it("shows no error and keeps the key when confirmation is cancelled", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		fake.handle("github_remove_signing_key", () => {
			throw Object.assign(new Error("Confirm it's you"), {
				info: { code: "confirmation_required", message: "Confirm it's you" },
			});
		});
		confirmations.setState({ asked: [] });
		draw(fake);
		open();
		fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(dialog.querySelector("button:last-child") as HTMLButtonElement);
		await waitFor(() => expect(confirmations.getState().asked).toHaveLength(1));
		answerConfirmation(false);
		await waitFor(() => expect(confirmations.getState().asked).toHaveLength(0));
		expect(screen.queryByRole("alert")).toBeNull();
		expect(screen.getByDisplayValue(KEY.public_key)).toBeDefined();
	});

	it("asks before replacing and keeps the key if told no, then replaces it", async () => {
		const fake = new FakeUdl();
		const next = { ...KEY, public_key: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAINew" };
		let current = KEY;
		fake.handle("github_signing_key", () => current);
		fake.handle("github_make_signing_key", () => {
			current = next;
			return next;
		});
		draw(fake);
		open();
		await screen.findByDisplayValue(KEY.public_key);
		fireEvent.click(screen.getByRole("button", { name: "Replace" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(dialog.querySelector("button:first-child") as HTMLButtonElement);
		expect(fake.calls.filter((call) => call.id === "github_make_signing_key")).toHaveLength(0);
		fireEvent.click(screen.getByRole("button", { name: "Replace" }));
		const again = await screen.findByRole("dialog");
		fireEvent.click(again.querySelector("button:last-child") as HTMLButtonElement);
		expect(await screen.findByDisplayValue(next.public_key)).toBeDefined();
	});

	it("asks before removing and keeps the key if told no", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		draw(fake);
		open();
		await screen.findByDisplayValue(KEY.public_key);
		fireEvent.click(screen.getByRole("button", { name: "Remove" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(dialog.querySelector("button:first-child") as HTMLButtonElement);
		expect(fake.calls.filter((call) => call.id === "github_remove_signing_key")).toHaveLength(0);
		expect(screen.getByDisplayValue(KEY.public_key)).toBeDefined();
	});

	it("shows no error when a make confirmation is cancelled", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => NONE);
		fake.handle("github_make_signing_key", () => {
			throw Object.assign(new Error("Confirm it's you"), {
				info: { code: "confirmation_required", message: "Confirm it's you" },
			});
		});
		confirmations.setState({ asked: [] });
		draw(fake);
		open();
		fireEvent.click(await screen.findByRole("button", { name: "Make a signing key" }));
		await waitFor(() => expect(confirmations.getState().asked).toHaveLength(1));
		answerConfirmation(false);
		await waitFor(() => expect(confirmations.getState().asked).toHaveLength(0));
		expect(screen.queryByRole("alert")).toBeNull();
		expect(screen.getByRole("button", { name: "Make a signing key" })).toBeDefined();
	});

	it("says how to copy by hand when the clipboard refuses", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		Object.defineProperty(navigator, "clipboard", {
			value: { writeText: vi.fn().mockRejectedValue(new Error("denied")) },
			configurable: true,
		});
		draw(fake);
		open();
		fireEvent.click(await screen.findByRole("button", { name: "Copy" }));
		expect(await screen.findByText(/copy it by hand/i)).toBeDefined();
	});

	it("does not read again when it is closed", async () => {
		const fake = new FakeUdl();
		let calls = 0;
		fake.handle("github_signing_key", () => {
			calls += 1;
			return KEY;
		});
		draw(fake);
		open();
		await screen.findByDisplayValue(KEY.public_key);
		const details = screen.getByText("Signing key").closest("details") as HTMLDetailsElement;
		details.open = false;
		fireEvent(details, new Event("toggle"));
		expect(calls).toBe(1);
	});

	it("shows the hint of a refusal", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		fake.handle("github_remove_signing_key", () => {
			throw Object.assign(new Error("no"), {
				info: { message: "it was refused", hint: "try again later" },
			});
		});
		draw(fake);
		open();
		fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(dialog.querySelector("button:last-child") as HTMLButtonElement);
		const alert = await screen.findByRole("alert");
		expect(alert.textContent).toContain("it was refused");
		expect(alert.textContent).toContain("try again later");
	});

	it("shows no steps when the answer has none and copies nothing for an empty key", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => ({
			public_key: "",
			made_at: null,
			steps: undefined,
		}));
		draw(fake);
		open();
		expect(await screen.findByRole("button", { name: "Copy" })).toBeDefined();
		fireEvent.click(screen.getByRole("button", { name: "Copy" }));
		expect(screen.queryByText("Copied")).toBeNull();
		expect(screen.queryByText(/Made/)).toBeNull();
	});
});
