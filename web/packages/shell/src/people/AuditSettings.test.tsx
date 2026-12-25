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
});
