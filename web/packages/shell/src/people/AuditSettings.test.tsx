import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AuditSettings } from "./AuditSettings";

const STATUS = {
	enabled: true,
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
};

function answer(body: unknown): Response {
	return new Response(JSON.stringify(body), {
		status: 200,
		headers: { "Content-Type": "application/json" },
	});
}

afterEach(() => {
	cleanup();
	vi.unstubAllGlobals();
});

describe("the audit log's settings", () => {
	it("shows the choices, marks the config file's own, and sends a switch", async () => {
		const bodies: unknown[] = [];
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
				const url = typeof input === "string" ? input : input instanceof URL ? input.href : input.url;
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
		const reads = await screen.findByLabelText("Reads by a person");
		expect((reads as HTMLInputElement).checked).toBe(false);
		expect((screen.getByLabelText("The address it came from") as HTMLInputElement).disabled).toBe(
			true,
		);
		fireEvent.click(reads);
		await waitFor(() => expect(bodies).toContainEqual({ reads: true }));
	});
});
