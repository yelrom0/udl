import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { fakeCtx, settle } from "./testing/fake";
import { shareWaiting, type WaitingLine } from "./waiting";
import { Widget } from "./widget";

const PROJECTS = { projects: [{ name: "udl", title: "udl" }] };

/** A line of the header's answer. */
function line(kind: string, key: string, project = "udl", workspace = "default"): WaitingLine {
	return { workspace, kind, key, title: key, project, blocking: false, since: null, task: null };
}

/** What the header has read. */
function read(lines: readonly WaitingLine[], failed: readonly string[] = []): void {
	act(() => {
		shareWaiting({ lines, failed, workspaces: ["default"], loaded: true });
	});
}

afterEach(() => {
	shareWaiting(null);
});

describe("the dashboard widget", () => {
	it("says it is reading, until the header has read", async () => {
		const fake = fakeCtx(() => PROJECTS);

		render(<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />);
		await settle();

		expect(screen.getByText("Reading what waits on a person…")).toBeTruthy();
	});

	it("counts what waits on a person in this project, without a read of its own", async () => {
		const fake = fakeCtx(() => PROJECTS);
		render(<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />);
		await settle();

		read([
			line("merge", "29.2"),
			line("merge", "29.3"),
			line("question", "Q-8"),
			line("action", "A-1"),
			line("action", "A-2"),
			line("action", "A-3"),
			line("answer", "29.4"),
			line("question", "Q-1", "other"),
			line("action", "A-1", "udl", "elsewhere"),
		]);

		expect(screen.getByText("2 ready to merge")).toBeTruthy();
		expect(screen.getByText("1 question")).toBeTruthy();
		expect(screen.getByText("3 to action")).toBeTruthy();
		expect(fake.calls.map((one) => one.name)).not.toContain("orch_inbox");

		read([line("question", "Q-8"), line("question", "Q-9")]);
		expect(screen.getByText("2 questions")).toBeTruthy();
		expect(screen.getByText("0 ready to merge")).toBeTruthy();
	});

	it("does not write the chosen project into the dashboard address", async () => {
		const replace = vi.spyOn(window.history, "replaceState");
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? {
						projects: [
							{ name: "alpha", title: "Alpha" },
							{ name: "beta", title: "Beta" },
						],
					}
				: {},
		);
		try {
			render(<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />);
			await settle();
			expect(replace).not.toHaveBeenCalled();
		} finally {
			replace.mockRestore();
		}
	});

	it("says when its projects cannot be read, and never reading beside the error", async () => {
		const fake = fakeCtx(() => {
			throw new Error("udl is not answering");
		});

		render(<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />);
		await settle();

		expect(await screen.findByText("udl is not answering")).toBeTruthy();
		expect(screen.queryByText("Reading what waits on a person…")).toBeNull();
	});

	it("says when what waits could not be read", async () => {
		const fake = fakeCtx(() => PROJECTS);
		render(<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />);
		await settle();

		read([], ["default"]);

		expect(screen.getByText("What waits on a person couldn't be read.")).toBeTruthy();
		expect(screen.queryByText("0 to action")).toBeNull();
	});

	it("says nothing waits on a person when there is no project yet", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [] };
			}
			throw new Error(`should not be asked: ${name}`);
		});

		render(<Widget slot="dashboard" plugin={fake.ctx.plugin} ctx={fake.ctx} />);
		await settle();

		expect(await screen.findByText("Nothing waits on a person.")).toBeTruthy();
		expect(screen.queryByText("Reading what waits on a person…")).toBeNull();
		expect(screen.queryByRole("alert")).toBeNull();
	});
});
