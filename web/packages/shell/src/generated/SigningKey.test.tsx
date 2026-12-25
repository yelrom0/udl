import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { FakeUdl } from "@udl/api/testing";
import { beforeEach, describe, expect, it } from "vitest";
import { ConfirmHost } from "../components/ConfirmHost";
import { confirms } from "../stores/confirms";
import { SigningKey } from "./SigningKey";

const KEY = {
	public_key: "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample",
	made_at: "2026-01-01T00:00:00Z",
	steps: ["GitHub → Settings → SSH and GPG keys → New SSH key", "Choose Signing Key"],
};
const NONE = { public_key: null, made_at: null, steps: [] };

function draw(fake: FakeUdl, canChange = true) {
	render(
		<>
			<SigningKey account="github:work" api={fake.api()} canChange={canChange} />
			<ConfirmHost />
		</>,
	);
}

beforeEach(() => {
	confirms.setState({ asked: [] });
});

describe("an account's signing key", () => {
	it("offers to make one when there is none", async () => {
		const fake = new FakeUdl();
		let current: { public_key: string | null; made_at: string | null; steps: string[] } = NONE;
		fake.handle("github_signing_key", () => current);
		fake.handle("github_make_signing_key", () => {
			current = KEY;
			return KEY;
		});
		draw(fake);

		expect(
			await screen.findByText(
				"udl can sign the commits its agents push, with a key that can do nothing else.",
			),
		).toBeDefined();
		fireEvent.click(screen.getByRole("button", { name: "Make a signing key" }));
		expect(await screen.findByDisplayValue(KEY.public_key)).toBeDefined();
	});

	it("shows the public key, when it was made and the steps, with replace and remove", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		draw(fake);

		expect(await screen.findByDisplayValue(KEY.public_key)).toBeDefined();
		expect(screen.getByText(KEY.steps[0] ?? "")).toBeDefined();
		expect(screen.getByRole("button", { name: "Copy" })).toBeDefined();
		expect(screen.getByRole("button", { name: "Replace" })).toBeDefined();
		expect(screen.getByRole("button", { name: "Remove" })).toBeDefined();
	});

	it("shows the key and steps without buttons to somebody who may not change it", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		draw(fake, false);

		expect(await screen.findByDisplayValue(KEY.public_key)).toBeDefined();
		expect(screen.queryByRole("button", { name: "Replace" })).toBeNull();
		expect(screen.queryByRole("button", { name: "Remove" })).toBeNull();
	});

	it("shows a refusal as text", async () => {
		const fake = new FakeUdl();
		fake.handle("github_signing_key", () => KEY);
		fake.handle("github_remove_signing_key", () => {
			throw new Error("Confirm it's you first");
		});
		draw(fake);

		fireEvent.click(await screen.findByRole("button", { name: "Remove" }));
		const dialog = await screen.findByRole("dialog");
		fireEvent.click(dialog.querySelector("button:last-child") as HTMLButtonElement);
		await waitFor(() => expect(screen.getByRole("alert")).toBeDefined());
		expect(screen.getByRole("alert").textContent).toContain("Confirm it's you first");
	});
});
