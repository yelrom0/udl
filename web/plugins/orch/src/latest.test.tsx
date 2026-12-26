import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { JsonObject, JsonValue } from "@udl/ui-sdk";
import { afterEach, describe, expect, it } from "vitest";
import { LatestWidget } from "./latest";
import { chooseProject } from "./stores/project";
import { fakeCtx } from "./testing/fake";

interface Report extends Record<string, string> {
	id: string;
	project: string;
	author: string;
	text: string;
	at: string;
}

function report(n: number, overrides: Partial<Report> = {}): Report {
	const at = new Date(Date.UTC(2026, 11, 26, 12, 0, n)).toISOString();
	return {
		id: `r${n}`,
		project: "udl",
		author: "supervisor",
		text: `Report number ${n}`,
		at,
		...overrides,
	};
}

function setup(reports: Report[], projects = [{ name: "udl", title: "UDL" }]) {
	const state = { reports: [...reports], projects };
	const fake = fakeCtx((name: string, request: JsonObject): JsonValue => {
		if (name === "orch_list_projects") {
			return { projects: state.projects };
		}
		if (name === "orch_reports") {
			const project = typeof request.project === "string" ? request.project : "";
			const offset = typeof request.offset === "number" ? request.offset : 0;
			const limit = typeof request.limit === "number" ? request.limit : 100;
			const matching =
				project === "" ? state.reports : state.reports.filter((one) => one.project === project);
			return {
				project: project === "" ? null : project,
				reports: matching.slice(offset, offset + limit),
				total: matching.length,
			};
		}
		return {};
	});
	return { fake, state };
}

function renderLatest(ctx: ReturnType<typeof fakeCtx>["ctx"]) {
	return render(<LatestWidget slot="dashboard-top" plugin={ctx.plugin} ctx={ctx} />);
}

afterEach(() => {
	chooseProject("");
});

describe("LatestWidget", () => {
	it("says in one line that nothing is written yet", async () => {
		const { fake } = setup([]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText(/no summary yet/i)).toBeTruthy();
		});
	});

	it("shows one report with no navigation when there is only one", async () => {
		const { fake } = setup([report(1)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		expect(screen.getByText("1 of 1")).toBeTruthy();
		expect((screen.getByRole("button", { name: "Older" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
		expect((screen.getByRole("button", { name: "Newer" }) as HTMLButtonElement).disabled).toBe(
			true,
		);
		expect(screen.queryByRole("button", { name: "Newest" })).toBeNull();
		expect(screen.getByText("supervisor")).toBeTruthy();
		expect(screen.queryByText("udl")).toBeNull();
	});

	it("shows a count and moves between the ends of 48 reports", async () => {
		const reports = Array.from({ length: 48 }, (_, index) => report(index + 1));
		const { fake } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		expect(screen.getByText("1 of 48")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Older" }));
		expect(screen.getByText("Report number 2")).toBeTruthy();
		expect(screen.getByText("2 of 48")).toBeTruthy();
		expect(screen.getByRole("button", { name: "Newest" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Newest" }));
		expect(screen.getByText("Report number 1")).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Newest" })).toBeNull();
	});

	it("moves with the arrow keys only while the section has focus and not while typing", async () => {
		const reports = Array.from({ length: 4 }, (_, index) => report(index + 1));
		const { fake } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const section = screen.getByRole("region", { name: "Latest" });
		fireEvent.keyDown(document.body, { key: "ArrowLeft" });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		section.focus();
		fireEvent.keyDown(section, { key: "ArrowLeft" });
		expect(screen.getByText("Report number 2")).toBeTruthy();
		fireEvent.keyDown(section, { key: "ArrowRight" });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		const input = document.createElement("input");
		section.appendChild(input);
		input.focus();
		fireEvent.keyDown(input, { key: "ArrowLeft" });
		expect(screen.getByText("Report number 1")).toBeTruthy();
	});

	it("shows a new report at once when reading the newest", async () => {
		const { fake, state } = setup([report(1)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		state.reports.unshift(report(2));
		act(() => {
			fake.emit("orch.report.written", { project: "udl", author: "supervisor", id: "r2" });
		});
		await waitFor(() => {
			expect(screen.getByText("Report number 2")).toBeTruthy();
		});
		expect(screen.getByText("1 of 2")).toBeTruthy();
	});

	it("stays on an older report and says one is new", async () => {
		const { fake, state } = setup([report(1), report(2)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		fireEvent.click(screen.getByRole("button", { name: "Older" }));
		expect(screen.getByText("Report number 2")).toBeTruthy();
		state.reports.unshift(report(3));
		act(() => {
			fake.emit("orch.report.written", { project: "udl", author: "supervisor", id: "r3" });
		});
		await waitFor(() => {
			expect(screen.getByText("1 new")).toBeTruthy();
		});
		expect(screen.getByText("Report number 2")).toBeTruthy();
		expect(screen.getByText("3 of 3")).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: /Newest/ }));
		expect(screen.getByText("Report number 3")).toBeTruthy();
		expect(screen.queryByText("1 new")).toBeNull();
	});

	it("handles the report it shows being deleted on a refresh", async () => {
		const { fake, state } = setup([report(1), report(2)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		state.reports = [report(2)];
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByText("Report number 2")).toBeTruthy();
		});
		expect(screen.getByText("1 of 1")).toBeTruthy();
	});

	it("keeps the older report when a slow refresh answers after a step", async () => {
		const { fake, state } = setup([report(1), report(2)]);
		let release: (() => void) | undefined;
		let held = false;
		const originalCall = fake.ctx.call;
		fake.ctx.call = async (name, request) => {
			if (name === "orch_reports" && held) {
				held = false;
				await new Promise<void>((resolve) => {
					release = resolve;
				});
				return {
					project: "udl",
					reports: state.reports,
					total: state.reports.length,
				};
			}
			return originalCall(name, request);
		};
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		held = true;
		state.reports.unshift(report(3));
		act(() => {
			fake.emit("orch.report.written", { project: "udl", author: "supervisor", id: "r3" });
		});
		fireEvent.click(screen.getByRole("button", { name: "Older" }));
		expect(screen.getByText("Report number 2")).toBeTruthy();
		await act(async () => {
			release?.();
			await Promise.resolve();
		});
		await waitFor(() => {
			expect(screen.getByText("1 new")).toBeTruthy();
		});
		expect(screen.getByText("Report number 2")).toBeTruthy();
	});

	it("cuts text over 24 lines and remembers Show all across reports", async () => {
		const long = Array.from({ length: 30 }, (_, index) => `line ${index + 1}`).join("\n");
		const { fake } = setup([report(1, { text: long }), report(2, { text: long })]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByRole("button", { name: "Show all" })).toBeTruthy();
		});
		expect(screen.getByText(/line 24/)).toBeTruthy();
		expect(screen.queryByText(/line 25/)).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Show all" }));
		expect(screen.getByText(/line 30/)).toBeTruthy();
		expect(screen.queryByRole("button", { name: "Show all" })).toBeNull();
		fireEvent.click(screen.getByRole("button", { name: "Older" }));
		expect(screen.getByText(/line 30/)).toBeTruthy();
	});

	it("draws the text as sanitized markdown with who, when and which project", async () => {
		const at = "2026-12-26T12:00:00Z";
		const { fake } = setup(
			[
				report(1, {
					text: "**Bold** <script>alert(1)</script>\n\n- one\n- two",
					at,
				}),
			],
			[
				{ name: "udl", title: "UDL" },
				{ name: "other", title: "Other" },
			],
		);
		chooseProject("udl");
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Bold").tagName).toBe("STRONG");
		});
		expect(screen.getAllByRole("listitem")).toHaveLength(2);
		expect(document.querySelector("script")).toBeNull();
		const time = document.querySelector("time");
		expect(time?.getAttribute("datetime")).toBe(at);
		expect(time?.getAttribute("title")).toBeTruthy();
		expect(screen.getByText("udl")).toBeTruthy();
	});

	it("is not drawn at all when reports may not be read", async () => {
		const fake = fakeCtx((name: string) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_reports") {
				const error = new Error("not allowed") as Error & { status: number };
				error.status = 403;
				throw error;
			}
			return {};
		});
		const { container } = renderLatest(fake.ctx);
		await waitFor(() => {
			expect(container.querySelector('[role="region"]')).toBeNull();
		});
		expect(screen.queryByText("Latest")).toBeNull();
	});

	it("jumps to a day in the days menu", async () => {
		const reports = [
			report(1, { at: "2026-12-26T12:00:00Z" }),
			report(2, { at: "2026-12-25T12:00:00Z" }),
			report(3, { at: "2026-12-24T12:00:00Z" }),
		];
		const { fake } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		fireEvent.click(screen.getByRole("button", { name: "Days" }));
		fireEvent.click(screen.getByRole("menuitem", { name: /2026-12-24/ }));
		expect(screen.getByText("Report number 3")).toBeTruthy();
		expect(screen.getByText("3 of 3")).toBeTruthy();
	});
});
