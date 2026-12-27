import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { fakeCtx } from "../testing/fake";
import { localTime, stateWords, TestsHere } from "./tests";

const GATE = {
	id: "job-1",
	purpose: "push",
	check: "gate",
	state: "passed",
	host: "local",
	queued_at: "2026-12-25T02:00:00Z",
	started_at: "2026-12-25T02:00:05Z",
	ended_at: "2026-12-25T02:03:00Z",
	why: "",
	output: "all good",
	pull: "https://github.com/yelrom0/udl/pull/9",
};

describe("TestsHere", () => {
	it("draws jobs newest first with words and local times, reads only the newest output, and opens the rest", async () => {
		const fake = fakeCtx((name, request) => {
			if (name === "orch_gates") {
				return {
					items: [
						{
							...GATE,
							id: "job-3",
							state: "failed",
							queued_at: "2026-12-25T01:00:00Z",
							why: "make check failed",
							output: "",
						},
						{ ...GATE, output: "" },
					],
				};
			}
			if (name === "orch_get_gate") {
				const job = request?.job;
				return job === "job-3"
					? { ...GATE, id: "job-3", output: "failed tail" }
					: { ...GATE, id: "job-1", output: "all good" };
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
		render(<TestsHere ctx={fake.ctx} project="udl" repo="udl" task="1" />);
		await waitFor(() => expect(screen.getByText("all good")).toBeTruthy());
		// (Only the newest ended job was read by itself.)
		expect(fake.calls.filter((call) => call.name === "orch_get_gate")).toHaveLength(1);
		expect(screen.getByText("Passed")).toBeTruthy();
		expect(screen.getByText("Failed")).toBeTruthy();
		expect(screen.getByText("make check failed")).toBeTruthy();
		const rows = screen.getByLabelText("Gate jobs").querySelectorAll("li");
		expect(rows[0]?.textContent).toContain("Passed");
		expect(rows[1]?.textContent).toContain("Failed");
		expect(document.body.textContent).toContain(`Queued ${localTime(GATE.queued_at)}`);
		expect(document.body.textContent).toContain("ended ");
		fireEvent.click(screen.getByRole("button", { name: "Show output" }));
		await waitFor(() => expect(screen.getByText("failed tail")).toBeTruthy());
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
		expect(fake.calls.find((call) => call.name === "orch_run_checks")?.request).toMatchObject({
			key: "1",
			project: "udl",
			check: "gate",
		});
	});

	it("offers only the task's own repo checks", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_get_project") {
				return {
					repos: [
						{ name: "udl", checks: { e2e: ["make", "e2e"] } },
						{ name: "other", checks: { lint: ["make", "lint"] } },
					],
				};
			}
			return { items: [] };
		});
		render(<TestsHere ctx={fake.ctx} project="udl" repo="udl" task="1" />);
		await waitFor(() => expect(screen.getByRole("button", { name: "Run e2e" })).toBeTruthy());
		expect(screen.queryByRole("button", { name: "Run lint" })).toBeNull();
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
		render(<TestsHere ctx={fake.ctx} project="udl" repo="udl" task="1" />);
		await waitFor(() => expect(screen.getByRole("button", { name: "Stop" })).toBeTruthy());
		expect(screen.getByText("Waiting its turn")).toBeTruthy();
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
		render(<TestsHere ctx={fake.ctx} project="udl" repo="udl" task="1" />);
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
		render(<TestsHere ctx={fake.ctx} project="udl" repo="udl" task="1" />);
		await waitFor(() => expect(spy).toHaveBeenCalled());
		const before = spy.mock.calls.length;
		fake.emitChange("orch_gate_job", "project:udl");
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
				return { repos: [null, { name: "udl", checks: null }] };
			}
			return null;
		});
		render(<TestsHere ctx={fake.ctx} project="udl" repo="udl" task="1" />);
		await waitFor(() =>
			expect(fake.calls.some((call) => call.name === "orch_get_gate")).toBe(true),
		);
		expect(screen.getAllByRole("button", { name: "Run the gate" }).length).toBeGreaterThan(0);
	});

	it("does not read after it has gone", async () => {
		const fake = fakeCtx(() => ({ items: [], repos: [] }));
		const { unmount } = render(<TestsHere ctx={fake.ctx} project="udl" repo="udl" task="1" />);
		unmount();
		await Promise.resolve();
		expect(fake.calls.length).toBe(0);
	});

	it("uses the project's only repo for a task without one of its own", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_gates" || name === "orch_list_tests") {
				return { items: [] };
			}
			if (name === "orch_get_project") {
				return { repos: [{ name: "udl", checks: { e2e: ["make"] } }] };
			}
			return {};
		});
		render(<TestsHere ctx={fake.ctx} project="udl" repo="" task="1" />);
		await waitFor(() => expect(screen.getByRole("button", { name: "Run the gate" })).toBeTruthy());
	});

	it("names every job state in words", () => {
		expect(stateWords("waiting")).toBe("Waiting its turn");
		expect(stateWords("running")).toBe("Running");
		expect(stateWords("void")).toBe("Voided");
		expect(stateWords("stopped")).toBe("Stopped");
		expect(stateWords("other")).toBe("other");
		expect(localTime("")).toBe("");
		expect(localTime("not a date")).toBe("not a date");
	});
});
