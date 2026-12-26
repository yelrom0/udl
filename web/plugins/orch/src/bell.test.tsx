/**
 * The notification bell (29.16, 45.17): how many things wait on a person across every workspace
 * they may open — blocking questions first, then newest — each a link to its page in its
 * workspace with its project chosen, with no badge at zero.
 */

import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Bell } from "./bell";
import { type Fake, fakeCtx, settle } from "./testing/fake";
import { refreshWaitingNow } from "./waiting";

interface Line {
	readonly kind: string;
	readonly key: string;
	readonly title: string;
	readonly project: string;
	readonly blocking?: boolean;
	readonly since?: string;
	readonly task?: string;
	readonly owner_kind?: string;
}

/** A fake whose workspaces list is `workspaces`, and whose calls answer `byWorkspace`. */
function withWorkspaces(
	workspaces: string[],
	byWorkspace: (workspace: string) => Line[] | Promise<Line[]>,
): Fake {
	vi.stubGlobal(
		"fetch",
		vi.fn(
			async () =>
				new Response(JSON.stringify({ workspaces }), {
					status: 200,
					headers: { "Content-Type": "application/json" },
				}),
		),
	);
	const fake = fakeCtx(async () => ({ lines: [] }));
	const original = fake.ctx.callIn;
	fake.ctx.callIn = async (workspace, name, request) => {
		if (name !== "orch_waiting") {
			return original(workspace, name, request);
		}
		const lines = await byWorkspace(workspace);
		fake.calls.push({ name, request: request ?? {}, workspace });
		return {
			lines: lines.map((one) => ({
				kind: one.kind,
				key: one.key,
				title: one.title,
				project: one.project,
				blocking: one.blocking ?? false,
				since: one.since ?? null,
				task: one.task ?? null,
				owner_kind: one.owner_kind ?? null,
			})),
			updated_at: "2026-12-26T00:00:00Z",
		};
	};
	return fake;
}

afterEach(() => {
	vi.unstubAllGlobals();
	localStorage.clear();
});

describe("the bell across workspaces", () => {
	it("counts and lists lines from two workspaces with two projects each, blocking first then newest", async () => {
		const fake = withWorkspaces(["alpha", "beta"], (workspace) =>
			workspace === "alpha"
				? [
						{
							kind: "question",
							key: "Q-1",
							title: "Alpha small",
							project: "p1",
							since: "2026-12-26T10:00:00Z",
						},
						{
							kind: "action",
							key: "A-1",
							title: "Alpha due",
							project: "p2",
							since: "2026-12-26T11:00:00Z",
						},
					]
				: [
						{
							kind: "question",
							key: "Q-2",
							title: "Beta blocker",
							project: "p3",
							blocking: true,
							since: "2026-12-25T09:00:00Z",
						},
						{
							kind: "merge",
							key: "1.1",
							title: "Beta pull",
							project: "p4",
							task: "1.1",
							since: "2026-12-26T09:00:00Z",
						},
					],
		);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("4 things wait on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("4 things wait on you"));

		const links = screen.getAllByRole("link");
		expect(links[0]?.textContent).toContain("Beta blocker");
		expect(links[0]?.textContent).toContain("beta › p3");
		expect(links[0]?.getAttribute("href")).toBe("/ui/w/beta/p/orch/questions/Q-2");
		expect(links[1]?.textContent).toContain("Alpha due");
		expect(links[1]?.textContent).toContain("alpha › p2");
		expect(links[1]?.getAttribute("href")).toBe("/ui/w/alpha/p/orch/actions#A-1");
		const merge = links.find((one) => one.textContent?.includes("Beta pull"));
		expect(merge?.getAttribute("href")).toBe("/ui/w/beta/p/orch/merge#merge-1.1");

		fireEvent.click(links[0] as HTMLAnchorElement);
		expect(localStorage.getItem("udl.orch.project:beta")).toBe("p3");
	});

	it("shows a guest only the lines of the project they are in", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "action", key: "A-1", title: "In my project", project: "mine" },
		]);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("1 thing waits on you")).toBeTruthy();
		});
	});

	it("drops a workspace's lines when the person is taken out of it at the next read", async () => {
		let allowed = true;
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () =>
					new Response(JSON.stringify({ workspaces: ["alpha", "beta"] }), { status: 200 }),
			),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		fake.ctx.callIn = async (workspace, name, request) => {
			if (name !== "orch_waiting") {
				return { lines: [] };
			}
			fake.calls.push({ name, request: request ?? {}, workspace });
			if (workspace === "beta" && !allowed) {
				const refusal = Object.assign(new Error("Not allowed"), { status: 403 });
				throw refusal;
			}
			return {
				lines: [
					{
						kind: "question",
						key: "Q-1",
						title: workspace === "alpha" ? "Alpha asks" : "Beta asks",
						project: "p",
					},
				],
			};
		};
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("2 things wait on you")).toBeTruthy();
		});
		allowed = false;
		await act(async () => {
			document.dispatchEvent(new Event("visibilitychange"));
			await settle();
		});
		await waitFor(() => {
			expect(screen.getByLabelText("1 thing waits on you")).toBeTruthy();
		});
	});

	it("leaves out a workspace without the orchestrator and says which one failed", async () => {
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () =>
					new Response(JSON.stringify({ workspaces: ["alpha", "plain", "broken"] }), {
						status: 200,
					}),
			),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		fake.ctx.callIn = async (workspace, name, request) => {
			if (name !== "orch_waiting") {
				return { lines: [] };
			}
			fake.calls.push({ name, request: request ?? {}, workspace });
			if (workspace === "plain") {
				throw Object.assign(new Error("Not found"), { status: 404 });
			}
			if (workspace === "broken") {
				throw new Error("connection refused");
			}
			return {
				lines: [{ kind: "question", key: "Q-1", title: "Alpha asks", project: "p" }],
			};
		};
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("1 thing waits on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("1 thing waits on you"));
		expect(screen.getByText("broken couldn't be read")).toBeTruthy();
		expect(screen.queryByText(/plain/)).toBeNull();
	});

	it("says nothing waits at zero", async () => {
		const fake = withWorkspaces(["alpha"], () => []);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("Nothing waits on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("Nothing waits on you"));
		expect(screen.getByText("Nothing waits on you", { selector: "li" })).toBeTruthy();
	});

	it("draws a title with markup as text", async () => {
		const title = "<b>bold</b> & <script>alert(1)</script>";
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "question", key: "Q-1", title, project: "p" },
		]);
		const { container } = render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("1 thing waits on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("1 thing waits on you"));
		expect(screen.getByText(title)).toBeTruthy();
		expect(container.querySelector("script")).toBeNull();
	});

	it("reads the open workspace again on its events, so a new question shows without a reload", async () => {
		let asked = 0;
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response(JSON.stringify({ workspaces: ["default"] }), { status: 200 })),
		);
		const fake = fakeCtx(async () => ({ lines: [] }));
		fake.ctx.callIn = async (workspace, name, request) => {
			if (name !== "orch_waiting") {
				return { lines: [] };
			}
			fake.calls.push({ name, request: request ?? {}, workspace });
			asked += 1;
			return {
				lines:
					asked === 1
						? []
						: [{ kind: "question", key: "Q-1", title: "New question", project: "p" }],
			};
		};
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("Nothing waits on you")).toBeTruthy();
		});
		await act(async () => {
			fake.emitChange("orch_question", "project:p", "default");
			await settle();
		});
		await waitFor(() => {
			expect(screen.getByLabelText("1 thing waits on you")).toBeTruthy();
		});
	});

	it("shows at most 30 lines and says how many more", async () => {
		const lines = Array.from({ length: 42 }, (_, index) => ({
			kind: "action",
			key: `A-${index + 1}`,
			title: `Action ${index + 1}`,
			project: "p",
			since: `2026-12-26T00:${String(index).padStart(2, "0")}:00Z`,
		}));
		const fake = withWorkspaces(["alpha"], () => lines);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("42 things wait on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("42 things wait on you"));
		expect(screen.getByRole("link", { name: "and 12 more" })).toBeTruthy();
		expect(
			screen.getAllByRole("link").filter((one) => one.textContent?.includes("Action ")),
		).toHaveLength(30);
	});

	it("counts mention answers and links a task's answer to the task", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{
				kind: "answer",
				key: "29.1",
				title: "Opus answered",
				project: "udl",
				owner_kind: "task",
				since: "2026-11-30T00:00:00Z",
			},
			{
				kind: "answer",
				key: "Q-1",
				title: "Sonnet answered on Q-1",
				project: "udl",
				owner_kind: "question",
				since: "2026-11-30T00:00:00Z",
			},
		]);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("2 things wait on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("2 things wait on you"));
		const taskLink = screen.getByRole("link", { name: /29\.1/ });
		expect(taskLink.getAttribute("href")).toBe("/ui/w/alpha/p/orch/tasks/29.1");
		const questionLink = screen.getByRole("link", { name: /Sonnet answered on Q-1/ });
		expect(questionLink.getAttribute("href")).toBe("/ui/w/alpha/p/orch/questions/Q-1");
	});
});

describe("the bell follows changes in every workspace", () => {
	it("reads a changed workspace that is not the open one, and ignores unknown workspaces", async () => {
		const fake = withWorkspaces(["alpha", "beta"], () => []);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_waiting")).toHaveLength(2);
		});
		const before = fake.calls.length;

		await act(async () => {
			fake.emitChange("orch_question", "project:p", "beta");
			await settle();
		});
		expect(fake.calls.slice(before).map((one) => one.workspace)).toEqual(["beta"]);

		const afterBeta = fake.calls.length;
		await act(async () => {
			fake.emitChange("orch_question", "project:p", "gamma");
			await settle();
		});
		expect(fake.calls.length).toBe(afterBeta);
	});

	it("reads all workspaces on a workspace wildcard or a kind wildcard", async () => {
		const fake = withWorkspaces(["alpha", "beta"], () => []);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_waiting")).toHaveLength(2);
		});
		const before = fake.calls.length;

		await act(async () => {
			fake.emitChange("orch_question", "project:p", "*");
			await settle();
		});
		expect(fake.calls.length - before).toBe(2);

		const beforeReload = fake.calls.length;
		await act(async () => {
			fake.emitChange("*", "workspace", "*");
			await settle();
		});
		expect(fake.calls.length - beforeReload).toBe(2);
	});

	it("reads again after a person finishes something locally", async () => {
		const fake = withWorkspaces(["alpha"], () => []);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_waiting")).toHaveLength(1);
		});
		const before = fake.calls.length;

		await act(async () => {
			refreshWaitingNow();
			await settle();
		});
		expect(fake.calls.length).toBeGreaterThan(before);
	});

	it("reads all workspaces again when the tab becomes visible, not when it hides", async () => {
		const fake = withWorkspaces(["alpha", "beta"], () => []);
		const original = document.visibilityState;
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls.filter((one) => one.name === "orch_waiting")).toHaveLength(2);
		});
		try {
			Object.defineProperty(document, "visibilityState", {
				value: "hidden",
				configurable: true,
			});
			document.dispatchEvent(new Event("visibilitychange"));
			await settle();
			const before = fake.calls.length;
			Object.defineProperty(document, "visibilityState", {
				value: "visible",
				configurable: true,
			});
			document.dispatchEvent(new Event("visibilitychange"));
			await settle();
			expect(fake.calls.length).toBeGreaterThan(before);
		} finally {
			Object.defineProperty(document, "visibilityState", {
				value: original,
				configurable: true,
			});
		}
	});
});
