import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { fakeCtx } from "../testing/fake";
import { TestsHere } from "./tests";

const GATE = {
	id: "job-1",
	purpose: "push",
	check: "gate",
	state: "passed",
	host: "local",
	queued_at: "2026-12-25T02:00:00Z",
	output: "all good",
	pull: "https://github.com/yelrom0/udl/pull/9",
};

describe("TestsHere", () => {
	it("draws jobs, their output, checks and found tests and stops them", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_gates") {
				return {
					items: [GATE, { ...GATE, id: "job-3", state: "failed", output: "" }],
				};
			}
			if (name === "orch_get_gate") {
				return { ...GATE, id: "job-3", output: "failed tail" };
			}
			if (name === "orch_list_tests") {
				return {
					items: [{ id: "t1", name: "unit", command: "pytest", host: "local", agent: "a" }],
				};
			}
			if (name === "orch_get_project") {
				return { repos: [{ name: "udl", checks: { e2e: ["make", "e2e"] } }] };
			}
			return {};
		});
		render(<TestsHere ctx={fake.ctx} key="1" project="udl" />);
		await waitFor(() => expect(screen.getByText("all good")).toBeTruthy());
		expect(screen.getByText("failed tail")).toBeTruthy();
		expect(screen.getByText("unit")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Stop" }));
		await waitFor(() =>
			expect(fake.calls.some((call) => call.name === "orch_stop_test")).toBe(true),
		);
		await waitFor(() => expect(screen.getByRole("button", { name: "Run the gate" })).toBeTruthy());
		fireEvent.click(screen.getByRole("button", { name: "Run the gate" }));
		await waitFor(() =>
			expect(fake.calls.some((call) => call.name === "orch_run_checks")).toBe(true),
		);
	});

	it("stops a waiting gate job", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_gates") {
				return { items: [{ ...GATE, id: "job-2", state: "waiting", output: "" }] };
			}
			if (name === "orch_get_project") {
				return { repos: [] };
			}
			return { items: [] };
		});
		render(<TestsHere ctx={fake.ctx} key="1" project="udl" />);
		await waitFor(() => expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy());
		fireEvent.click(screen.getByRole("button", { name: "Stop" }));
		await waitFor(() =>
			expect(fake.calls.some((call) => call.name === "orch_stop_gate")).toBe(true),
		);
	});

	it("says when there is no job and toasts a failed action", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_run_checks") {
				throw new Error("nope");
			}
			return { items: [], repos: [{ name: "udl", checks: { e2e: ["make"] } }] };
		});
		render(<TestsHere ctx={fake.ctx} key="1" project="udl" />);
		await waitFor(() => expect(screen.getByText("No gate job yet.")).toBeTruthy());
		fireEvent.click(screen.getByRole("button", { name: "Run e2e" }));
		await waitFor(() => expect(fake.toasts[0]?.message).toContain("nope"));
	});

	it("reads again when a gate event arrives", async () => {
		const spy = vi.fn();
		const fake = fakeCtx(() => ({ items: [], repos: [] }));
		const original = fake.ctx.call;
		fake.ctx.call = (name, request) => {
			spy();
			return original(name, request);
		};
		render(<TestsHere ctx={fake.ctx} key="1" project="udl" />);
		await waitFor(() => expect(spy).toHaveBeenCalled());
		const before = spy.mock.calls.length;
		fake.emit("orch.gate.ended", {});
		await waitFor(() => expect(spy.mock.calls.length).toBeGreaterThan(before));
	});

	it("copes with odd answers and a gate that cannot be read", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_gates") {
				return {
					items: [null, 5, { id: 7, state: "passed", output: 3, purpose: null, check: 1 }],
				};
			}
			if (name === "orch_get_gate") {
				throw new Error("gone");
			}
			if (name === "orch_list_tests") {
				return { items: [null, { id: 1, name: 2, command: 3, host: 4, agent: 5 }] };
			}
			if (name === "orch_get_project") {
				return { repos: [null, { name: 3, checks: null }] };
			}
			return null;
		});
		render(<TestsHere ctx={fake.ctx} key="1" project="udl" />);
		await waitFor(() =>
			expect(fake.calls.some((call) => call.name === "orch_get_gate")).toBe(true),
		);
		expect(screen.getAllByRole("button", { name: "Run the gate" }).length).toBeGreaterThan(0);
	});

	it("does not read after it has gone", async () => {
		const fake = fakeCtx(() => ({ items: [], repos: [] }));
		const { unmount } = render(<TestsHere ctx={fake.ctx} key="1" project="udl" />);
		unmount();
		await Promise.resolve();
		expect(fake.calls.length).toBe(0);
	});
});
