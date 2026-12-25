import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuditSettings } from "./AuditSettings";

const STATUS = {
	enabled: true,
	configured: null,
	signed: true,
	configured_choices: ["address"],
	choices: {
		changes: true,
		automations: true,
		ai_changes: true,
		ai_reads: true,
		reads: false,
		sensitive_reads: true,
		refused: true,
		streams: true,
		sign_ins: true,
		request: true,
		ai_contents: true,
		address: true,
		program: true,
		credential: true,
		links: true,
		changed: true,
	},
	sets: {},
};

function answer(body: unknown, status = 200): Response {
	return new Response(JSON.stringify(body), {
		status,
		headers: { "Content-Type": "application/json" },
	});
}

afterEach(() => {
	cleanup();
	vi.unstubAllGlobals();
});

describe("the audit log's settings", () => {
	it("chooses first, says what will no longer be recorded, and saves on Save", async () => {
		const bodies: unknown[] = [];
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
				const url =
					typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
				const path = new URL(url, "http://localhost").pathname;
				if (path.endsWith("/hub/audit/choices")) {
					bodies.push(JSON.parse(String(init?.body ?? "{}")));
					return answer({ choices: STATUS.choices, recorded: true });
				}
				if (path.endsWith("/hub/audit") && (init?.method ?? "GET").toUpperCase() === "POST") {
					return answer({ enabled: true, recorded: true });
				}
				return answer(STATUS);
			}),
		);
		render(<AuditSettings />);
		expect(await screen.findByText("Audit log")).toBeTruthy();
		const reads = await screen.findByLabelText(/Reads by a person/);
		expect((reads as HTMLInputElement).checked).toBe(false);
		expect((screen.getByLabelText(/The address/) as HTMLInputElement).disabled).toBe(true);
		fireEvent.click(reads);
		expect(await screen.findByText("Nothing will stop being recorded.")).toBeTruthy();
		fireEvent.click(screen.getByLabelText(/Changes by a person/));
		expect(await screen.findByText(/Will no longer be recorded: changes/)).toBeTruthy();
		expect(bodies).toEqual([]);
		fireEvent.click(screen.getByRole("button", { name: "Save" }));
		await waitFor(() => expect(bodies).toContainEqual({ changes: false, reads: true }));
	});

	it("does not show the section to somebody without the permission", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () =>
				answer(
					{
						code: "not_allowed",
						message: "Not allowed",
						hint: null,
						tool: null,
						retry_after: null,
					},
					403,
				),
			),
		);
		const { container } = render(<AuditSettings />);
		await waitFor(() => expect(container.innerHTML).toBe(""));
	});

	it("locks the main switch when the config file sets it", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => answer({ ...STATUS, configured: true })),
		);
		render(<AuditSettings />);
		const main = (await screen.findByLabelText("Record an audit log")) as HTMLInputElement;
		expect(main.disabled).toBe(true);
		expect(screen.getByText(/\[audit\] enabled/)).toBeTruthy();
	});

	it("says when the settings could not be read", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () =>
				answer(
					{
						code: "server_error",
						message: "Audit is unavailable",
						hint: null,
						tool: null,
						retry_after: null,
					},
					500,
				),
			),
		);
		render(<AuditSettings />);
		expect(await screen.findByText("Audit is unavailable")).toBeTruthy();
		expect(screen.queryByLabelText("Record an audit log")).toBeNull();
	});

	it("shows a plain failure that is not an Error", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => Promise.reject("offline")),
		);
		render(<AuditSettings />);
		expect(await screen.findByText("offline")).toBeTruthy();
	});

	it("keeps reading while the server has no choices", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => answer({ ...STATUS, choices: undefined })),
		);
		render(<AuditSettings />);
		expect(await screen.findByText("Reading the audit log's settings…")).toBeTruthy();
		expect(screen.queryByLabelText("Record an audit log")).toBeNull();
	});

	it("warns when checkpoints cannot be signed and lists no configured choices", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => answer({ ...STATUS, signed: false, configured_choices: [] })),
		);
		render(<AuditSettings />);
		expect(
			await screen.findByText("Checkpoints cannot be signed: the secret store is not available."),
		).toBeTruthy();
		expect(screen.queryByText(/Set in the config file, so not changeable here/)).toBeNull();
	});

	it("applies a preset but keeps what the config file sets", async () => {
		const least = { ...STATUS.choices, changes: false, reads: false, address: false };
		const everything = { ...STATUS.choices, changes: true, reads: true, address: true };
		vi.stubGlobal(
			"fetch",
			vi.fn(async () =>
				answer({
					...STATUS,
					configured_choices: ["address", "changed"],
					sets: { least, everything },
				}),
			),
		);
		render(<AuditSettings />);
		const changes = (await screen.findByLabelText(/Changes by a person/)) as HTMLInputElement;
		const address = screen.getByLabelText(/The address/) as HTMLInputElement;
		expect(changes.checked).toBe(true);
		expect(address.checked).toBe(true);

		fireEvent.click(screen.getByRole("button", { name: "Least" }));
		await waitFor(() => expect(changes.checked).toBe(false));
		expect(address.checked).toBe(true);
		expect(screen.getByText(/Will no longer be recorded: changes/)).toBeTruthy();

		fireEvent.click(screen.getByRole("button", { name: "Standard" }));
		expect(changes.checked).toBe(false);

		fireEvent.click(screen.getByRole("button", { name: "Everything" }));
		await waitFor(() => expect(changes.checked).toBe(true));
		expect((screen.getByLabelText(/Reads by a person/) as HTMLInputElement).checked).toBe(true);
		expect(address.checked).toBe(true);
	});

	it("turns the whole log off and saves only the switch", async () => {
		const bodies: unknown[] = [];
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
				const url =
					typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
				const path = new URL(url, "http://localhost").pathname;
				const method = (init?.method ?? "GET").toUpperCase();
				if (path.endsWith("/hub/audit") && method === "POST") {
					bodies.push(JSON.parse(String(init?.body ?? "{}")));
					return answer({ enabled: false, recorded: true });
				}
				if (path.endsWith("/hub/audit/choices")) {
					bodies.push(JSON.parse(String(init?.body ?? "{}")));
					return answer({ choices: STATUS.choices, recorded: true });
				}
				return answer(STATUS);
			}),
		);
		render(<AuditSettings />);
		const main = (await screen.findByLabelText("Record an audit log")) as HTMLInputElement;
		fireEvent.click(main);
		expect(await screen.findByText(/Will no longer be recorded: the whole audit log/)).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Save" }));
		await waitFor(() => expect(bodies).toEqual([{ enabled: false }]));
	});

	it("shows a refused save", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				const url =
					typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
				const path = new URL(url, "http://localhost").pathname;
				if (path.endsWith("/hub/audit/choices")) {
					return answer(
						{
							code: "not_allowed",
							message: "The config file sets this",
							hint: null,
							tool: null,
							retry_after: null,
						},
						500,
					);
				}
				return answer(STATUS);
			}),
		);
		render(<AuditSettings />);
		fireEvent.click(await screen.findByLabelText(/Reads by a person/));
		fireEvent.click(screen.getByRole("button", { name: "Save" }));
		expect(await screen.findByText("The config file sets this")).toBeTruthy();
	});

	it("shows a plain failure when saving", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) => {
				const url =
					typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
				const path = new URL(url, "http://localhost").pathname;
				if (path.endsWith("/hub/audit/choices")) {
					return Promise.reject("disk full");
				}
				return answer(STATUS);
			}),
		);
		render(<AuditSettings />);
		fireEvent.click(await screen.findByLabelText(/Reads by a person/));
		fireEvent.click(screen.getByRole("button", { name: "Save" }));
		expect(await screen.findByText("disk full")).toBeTruthy();
	});
});
