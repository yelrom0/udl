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
	const requests: JsonObject[] = [];
	const fake = fakeCtx((name: string, request: JsonObject): JsonValue => {
		if (name === "orch_list_projects") {
			return { projects: state.projects };
		}
		if (name === "orch_reports") {
			requests.push(request);
			const project = typeof request.project === "string" ? request.project : "";
			const offset = typeof request.offset === "number" ? request.offset : 0;
			const limit = typeof request.limit === "number" ? request.limit : 100;
			const until = typeof request.until === "string" ? request.until : null;
			const matching =
				project === "" ? state.reports : state.reports.filter((one) => one.project === project);
			const cutoff = until === null ? Number.POSITIVE_INFINITY : new Date(until).getTime();
			const older = matching.filter((one) => new Date(one.at).getTime() < cutoff);
			const newer = matching.filter((one) => new Date(one.at).getTime() >= cutoff);
			const times = matching.map((one) => new Date(one.at).getTime());
			const oldest = times.length === 0 ? null : new Date(Math.min(...times)).toISOString();
			return {
				project: project === "" ? null : project,
				reports: older.slice(offset, offset + limit),
				total: matching.length,
				newer: until === null ? 0 : newer.length,
				oldest_at: oldest,
			};
		}
		return {};
	});
	return { fake, state, requests };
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

	it("cuts text over 24 lines and puts Show all back on every change of report", async () => {
		const long = Array.from({ length: 30 }, (_, index) => `line ${index + 1}`).join("\n");
		const { fake } = setup([
			report(1, { text: long }),
			report(2, { text: long }),
			report(3, { text: long }),
		]);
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
		expect(screen.queryByText(/line 30/)).toBeNull();
		expect(screen.getByRole("button", { name: "Show all" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Show all" }));
		const section = screen.getByRole("region", { name: "Latest" });
		fireEvent.keyDown(section, { key: "ArrowLeft" });
		expect(screen.queryByText(/line 30/)).toBeNull();
		expect(screen.getByRole("button", { name: "Show all" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "Show all" }));
		fireEvent.touchStart(section, { touches: [{ clientX: 100, clientY: 10 }] });
		fireEvent.touchEnd(section, { changedTouches: [{ clientX: 10, clientY: 10 }] });
		expect(screen.queryByText(/line 30/)).toBeNull();
		expect(screen.getByRole("button", { name: "Show all" })).toBeTruthy();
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

	it("jumps to a day with the date field and says how many are newer", async () => {
		const reports = [
			report(1, { at: "2026-12-26T12:00:00Z" }),
			report(2, { at: "2026-12-25T12:00:00Z" }),
			report(3, { at: "2026-12-24T12:00:00Z" }),
		];
		const { fake, requests } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const field = screen.getByLabelText("Go to a day");
		fireEvent.change(field, { target: { value: "2026-12-24" } });
		await waitFor(() => {
			expect(screen.getByText("Report number 3")).toBeTruthy();
		});
		expect(screen.getByText("3 of 3")).toBeTruthy();
		expect(requests.some((one) => typeof one.until === "string")).toBe(true);
		fireEvent.click(screen.getByRole("button", { name: /Newest/ }));
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		expect((field as HTMLInputElement).value).toBe("");
	});

	it("asks for ten at first and the next ten only near the end", async () => {
		const reports = Array.from({ length: 48 }, (_, index) => report(index + 1));
		const { fake, requests } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		expect(requests.filter((one) => one.offset === 0 || one.offset === undefined)).toHaveLength(1);
		expect(requests[0]?.limit).toBe(10);
		expect(requests.some((one) => one.offset === 10)).toBe(false);
		for (let step = 0; step < 8; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
		}
		await waitFor(() => {
			expect(requests.some((one) => one.offset === 10)).toBe(true);
		});
	});

	it("keeps the summary and puts one line above it when a refresh fails", async () => {
		const { fake } = setup([report(1)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const original = fake.ctx.call;
		fake.ctx.call = async (name, request) => {
			if (name === "orch_reports") {
				throw new Error("The hub did not answer.");
			}
			return original(name, request);
		};
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByRole("alert").textContent).toContain("The hub did not answer.");
		});
		expect(screen.getByText("Report number 1")).toBeTruthy();
	});

	it("moves to the older report on a swipe to the right", async () => {
		const { fake } = setup([report(1), report(2)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const section = screen.getByRole("region", { name: "Latest" });
		fireEvent.touchStart(section, { touches: [{ clientX: 10, clientY: 10 }] });
		fireEvent.touchEnd(section, { changedTouches: [{ clientX: 100, clientY: 10 }] });
		expect(screen.getByText("Report number 2")).toBeTruthy();
	});

	it("shows a visible focus ring on the section", async () => {
		const { fake } = setup([report(1)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByRole("region", { name: "Latest" })).toBeTruthy();
		});
		expect(screen.getByRole("region", { name: "Latest" }).className).toContain(
			"focus-visible:outline",
		);
	});

	it("limits the date field from the oldest report to today", async () => {
		const { fake } = setup([report(1, { at: "2026-12-20T12:00:00Z" })]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByLabelText("Go to a day")).toBeTruthy();
		});
		const field = screen.getByLabelText("Go to a day") as HTMLInputElement;
		expect(field.min).toBe("2026-12-20");
		expect(field.max).toBe(new Date().toLocaleDateString("en-CA"));
	});

	it("ignores arrow keys with a modifier and in every kind of editable field", async () => {
		const reports = Array.from({ length: 3 }, (_, index) => report(index + 1));
		const { fake } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const section = screen.getByRole("region", { name: "Latest" });
		for (const key of ["metaKey", "ctrlKey", "altKey"]) {
			fireEvent.keyDown(section, { key: "ArrowLeft", [key]: true });
			expect(screen.getByText("Report number 1")).toBeTruthy();
		}
		for (const tag of ["textarea", "select"]) {
			const field = document.createElement(tag);
			section.appendChild(field);
			fireEvent.keyDown(field, { key: "ArrowLeft" });
			expect(screen.getByText("Report number 1")).toBeTruthy();
		}
		const editable = document.createElement("div");
		Object.defineProperty(editable, "isContentEditable", { value: true });
		section.appendChild(editable);
		fireEvent.keyDown(editable, { key: "ArrowLeft" });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		fireEvent.keyDown(section, { key: "Enter" });
		expect(screen.getByText("Report number 1")).toBeTruthy();
	});

	it("ignores short, vertical and scrollable-area touches, and swipes both ways", async () => {
		const reports = Array.from({ length: 3 }, (_, index) => report(index + 1));
		const { fake } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const section = screen.getByRole("region", { name: "Latest" });
		fireEvent.touchStart(section, { touches: [] });
		fireEvent.touchEnd(section, { changedTouches: [{ clientX: 100, clientY: 10 }] });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		fireEvent.touchStart(section, { touches: [{ clientX: 10, clientY: 10 }] });
		fireEvent.touchEnd(section, { changedTouches: [] });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		fireEvent.touchStart(section, { touches: [{ clientX: 10, clientY: 10 }] });
		fireEvent.touchEnd(section, { changedTouches: [{ clientX: 20, clientY: 10 }] });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		fireEvent.touchStart(section, { touches: [{ clientX: 10, clientY: 10 }] });
		fireEvent.touchEnd(section, { changedTouches: [{ clientX: 10, clientY: 100 }] });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		const scroller = document.createElement("div");
		Object.defineProperty(scroller, "scrollWidth", { value: 200 });
		Object.defineProperty(scroller, "clientWidth", { value: 100 });
		scroller.style.overflowX = "auto";
		const inner = document.createElement("span");
		scroller.appendChild(inner);
		section.appendChild(scroller);
		fireEvent.touchStart(inner, { touches: [{ clientX: 10, clientY: 10 }] });
		fireEvent.touchEnd(inner, { changedTouches: [{ clientX: 100, clientY: 10 }] });
		expect(screen.getByText("Report number 1")).toBeTruthy();
		fireEvent.touchStart(section, { touches: [{ clientX: 10, clientY: 10 }] });
		fireEvent.touchEnd(section, { changedTouches: [{ clientX: 100, clientY: 10 }] });
		expect(screen.getByText("Report number 2")).toBeTruthy();
		fireEvent.touchStart(section, { touches: [{ clientX: 100, clientY: 10 }] });
		fireEvent.touchEnd(section, { changedTouches: [{ clientX: 10, clientY: 10 }] });
		expect(screen.getByText("Report number 1")).toBeTruthy();
	});

	it("clears the day back to the newest and ignores an incomplete date", async () => {
		const reports = [
			report(1, { at: "2026-12-26T12:00:00Z" }),
			report(2, { at: "2026-12-24T12:00:00Z" }),
		];
		const { fake, requests } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const field = screen.getByLabelText("Go to a day") as HTMLInputElement;
		fireEvent.change(field, { target: { value: "2026-12" } });
		expect(requests.some((one) => typeof one.until === "string")).toBe(false);
		fireEvent.change(field, { target: { value: "2026-12-24" } });
		await waitFor(() => {
			expect(screen.getByText("Report number 2")).toBeTruthy();
		});
		fireEvent.change(field, { target: { value: "" } });
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		expect(field.value).toBe("");
	});

	it("hides the section when a refresh is refused", async () => {
		const { fake } = setup([report(1)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		fake.ctx.call = async (name) => {
			if (name === "orch_reports") {
				const error = new Error("not allowed") as Error & { status: number };
				error.status = 403;
				throw error;
			}
			return {};
		};
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.queryByRole("region", { name: "Latest" })).toBeNull();
		});
	});

	it("counts a report added while a day is shown as newer", async () => {
		const { fake, state } = setup([
			report(1, { at: "2026-12-26T12:00:00Z" }),
			report(2, { at: "2026-12-24T12:00:00Z" }),
		]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const field = screen.getByLabelText("Go to a day");
		fireEvent.change(field, { target: { value: "2026-12-24" } });
		await waitFor(() => {
			expect(screen.getByText("Report number 2")).toBeTruthy();
		});
		state.reports.unshift(report(3, { at: "2026-12-26T13:00:00Z" }));
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByText("1 new")).toBeTruthy();
		});
		expect(screen.getByText("3 of 3")).toBeTruthy();
	});

	it("keeps the summary when loading older reports fails", async () => {
		const reports = Array.from({ length: 48 }, (_, index) => report(index + 1));
		const { fake } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const original = fake.ctx.call;
		fake.ctx.call = async (name, request) => {
			if (name === "orch_reports" && request?.offset === 10) {
				throw new Error("Older reports failed.");
			}
			return original(name, request);
		};
		for (let step = 0; step < 8; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
		}
		await waitFor(() => {
			expect(screen.getByRole("alert").textContent).toContain("Older reports failed.");
		});
		expect(screen.getByText("Report number 9")).toBeTruthy();
	});

	it("hides the section when loading older reports is refused", async () => {
		const reports = Array.from({ length: 48 }, (_, index) => report(index + 1));
		const { fake } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const original = fake.ctx.call;
		fake.ctx.call = async (name, request) => {
			if (name === "orch_reports" && request?.offset === 10) {
				const error = new Error("not allowed") as Error & { status: number };
				error.status = 403;
				throw error;
			}
			return original(name, request);
		};
		for (let step = 0; step < 8; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
		}
		await waitFor(() => {
			expect(screen.queryByRole("region", { name: "Latest" })).toBeNull();
		});
	});

	it("shows the error alone when the first load fails", async () => {
		const fake = fakeCtx((name: string) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_reports") {
				throw new Error("The hub did not answer.");
			}
			return {};
		});
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByRole("alert").textContent).toContain("The hub did not answer.");
		});
		expect(screen.queryByText(/Report number/)).toBeNull();
	});

	it("ignores an event for another project and handles an empty list's keys", async () => {
		chooseProject("udl");
		const { fake, requests } = setup(
			[report(1)],
			[
				{ name: "udl", title: "UDL" },
				{ name: "other", title: "Other" },
			],
		);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		const before = requests.length;
		act(() => {
			fake.emit("orch.report.written", { project: "other", author: "a", id: "r9" });
		});
		expect(requests.length).toBe(before);
		fireEvent.keyDown(screen.getByRole("region", { name: "Latest" }), { key: "ArrowLeft" });
		expect(screen.getByText("Report number 1")).toBeTruthy();

		const empty = setup([]);
		render(
			<LatestWidget slot="dashboard-top" plugin={empty.fake.ctx.plugin} ctx={empty.fake.ctx} />,
		);
		await waitFor(() => {
			expect(screen.getAllByText(/no summary yet/i).length).toBeGreaterThan(0);
		});
		fireEvent.keyDown(screen.getAllByRole("region", { name: "Latest" })[1] ?? document.body, {
			key: "ArrowLeft",
		});
	});

	it("moves to the nearest report when the one shown is deleted while on an older one", async () => {
		const { fake, state } = setup([report(1), report(2), report(3)]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		fireEvent.click(screen.getByRole("button", { name: "Older" }));
		expect(screen.getByText("Report number 2")).toBeTruthy();
		state.reports = [report(1), report(3)];
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByText("Report number 3")).toBeTruthy();
		});
		expect(screen.getByText("2 of 2")).toBeTruthy();
	});

	it("loads the newest when a focus comes before the first answer", async () => {
		const fake = fakeCtx((name: string) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			return {};
		});
		const original = fake.ctx.call;
		let first = true;
		fake.ctx.call = async (name, request) => {
			if (name === "orch_reports" && first) {
				first = false;
				await new Promise((resolve) => setTimeout(resolve, 30));
				return { project: "udl", reports: [report(1)], total: 1 };
			}
			if (name === "orch_reports") {
				return {
					project: "udl",
					reports: [report(2)],
					total: 1,
				};
			}
			return original(name, request);
		};
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByLabelText("Go to a day")).toBeTruthy();
		});
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByText("Report number 2")).toBeTruthy();
		});
		expect(screen.getByText("1 of 1")).toBeTruthy();
	});

	it("keeps loading older reports after an event arrives while they are being read", async () => {
		const reports = Array.from({ length: 48 }, (_, index) => report(index + 1));
		const { fake, requests } = setup(reports);
		let release: (() => void) | undefined;
		let held = false;
		const original = fake.ctx.call;
		fake.ctx.call = async (name, request) => {
			if (name === "orch_reports" && held) {
				held = false;
				await new Promise<void>((resolve) => {
					release = resolve;
				});
			}
			return original(name, request);
		};
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		held = true;
		for (let step = 0; step < 8; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
		}
		await waitFor(() => {
			expect(release).toBeDefined();
		});
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await act(async () => {
			release?.();
			await Promise.resolve();
		});
		await waitFor(() => {
			expect(requests.some((one) => one.offset === 10)).toBe(true);
		});
		for (let step = 0; step < 45; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
			await act(async () => {
				await Promise.resolve();
			});
			if (screen.queryByText("Report number 48") !== null) {
				break;
			}
		}
		await waitFor(() => {
			expect(screen.getByText("Report number 48")).toBeTruthy();
		});
	});

	it("drops a report deleted from the newest answer on a refresh", async () => {
		const reports = Array.from({ length: 12 }, (_, index) => report(12 - index));
		const { fake, state } = setup(reports);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 12")).toBeTruthy();
		});
		state.reports = state.reports.filter((one) => one.id !== "r11");
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByText("1 of 11")).toBeTruthy();
		});
		for (let step = 0; step < 10; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
			await act(async () => {
				await Promise.resolve();
			});
		}
		await waitFor(() => {
			expect(screen.getByText("Report number 1")).toBeTruthy();
		});
		expect(screen.queryByText("Report number 11")).toBeNull();
	});

	it("starts over with the fresh ones when more than ten new ones came at once", async () => {
		const { fake, state } = setup(Array.from({ length: 12 }, (_, index) => report(12 - index)));
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 12")).toBeTruthy();
		});
		state.reports = [
			...Array.from({ length: 12 }, (_, index) => report(24 - index)),
			...state.reports,
		];
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByText("Report number 24")).toBeTruthy();
		});
		expect(screen.getByText("1 of 24")).toBeTruthy();
		for (let step = 0; step < 9; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
			await act(async () => {
				await Promise.resolve();
			});
		}
		await waitFor(() => {
			expect(screen.getByText("Report number 15")).toBeTruthy();
		});
		fireEvent.click(screen.getByRole("button", { name: "Older" }));
		await waitFor(() => {
			expect(screen.getByText("Report number 14")).toBeTruthy();
		});
	});

	it("ends a running load-more when a refresh starts over with fresh ones", async () => {
		const { fake, state } = setup(Array.from({ length: 12 }, (_, index) => report(12 - index)));
		let release: (() => void) | undefined;
		let held = false;
		const original = fake.ctx.call;
		fake.ctx.call = async (name, request) => {
			if (name === "orch_reports" && held) {
				held = false;
				await new Promise<void>((resolve) => {
					release = resolve;
				});
			}
			return original(name, request);
		};
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Report number 12")).toBeTruthy();
		});
		held = true;
		for (let step = 0; step < 8; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
		}
		await waitFor(() => {
			expect(release).toBeDefined();
		});
		state.reports = [
			...Array.from({ length: 12 }, (_, index) => report(24 - index)),
			...state.reports,
		];
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(screen.getByText("Report number 24")).toBeTruthy();
		});
		await act(async () => {
			release?.();
			await Promise.resolve();
		});
		expect(screen.queryByText("Report number 2")).toBeNull();
		for (let step = 0; step < 8; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
		}
		await act(async () => {
			await Promise.resolve();
		});
		for (let step = 0; step < 2; step += 1) {
			fireEvent.click(screen.getByRole("button", { name: "Older" }));
		}
		await waitFor(() => {
			expect(screen.getByText("Report number 14")).toBeTruthy();
		});
		expect(screen.queryByText("Report number 2")).toBeNull();
	});

	it("refreshes an empty list without a current report", async () => {
		const { fake, requests } = setup([]);
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText(/no summary yet/i)).toBeTruthy();
		});
		const before = requests.length;
		act(() => {
			window.dispatchEvent(new Event("focus"));
		});
		await waitFor(() => {
			expect(requests.length).toBeGreaterThan(before);
		});
		expect(screen.getByText(/no summary yet/i)).toBeTruthy();
	});

	it("ignores malformed reports and dates, and moves on a minute", async () => {
		const fake = fakeCtx((name: string) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			if (name === "orch_reports") {
				return {
					project: "udl",
					reports: [
						{ id: "", text: "No id" },
						{ id: "r1", project: "udl", author: "a", text: "Bad date", at: "not-a-date" },
					],
					total: 2,
					oldest_at: "not-a-date",
				};
			}
			return {};
		});
		renderLatest(fake.ctx);
		await waitFor(() => {
			expect(screen.getByText("Bad date")).toBeTruthy();
		});
		const time = document.querySelector("time");
		expect(time?.getAttribute("title")).toBe("not-a-date");
		const before = time?.textContent;
		await act(async () => {
			await new Promise((resolve) => setTimeout(resolve, 50));
		});
		expect(document.querySelector("time")?.textContent).toBe(before);
	});
});
