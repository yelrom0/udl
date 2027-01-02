/**
 * The notification bell (29.16, 45.17): how many things wait on a person across every workspace
 * they may open — blocking questions first, then newest — each a link to its page in its
 * workspace with its project chosen, with no badge at zero.
 */

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { Bell } from "./bell";
import { type Fake, fakeCtx, settle } from "./testing/fake";
import { hideWaiting, refreshWaitingNow } from "./waiting";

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
	it("counts and lists lines from two workspaces, newest first", async () => {
		const fake = withWorkspaces(["alpha", "beta"], (workspace) =>
			workspace === "alpha"
				? [
						{
							kind: "merge",
							key: "2.1",
							title: "Alpha pull",
							project: "p1",
							task: "2.1",
							since: "2026-12-26T12:00:00Z",
						},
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
		fireEvent.click(await screen.findByLabelText("2 notifications"));

		const links = screen.getAllByRole("link");
		expect(links[0]?.textContent).toContain("Alpha pull");
		expect(links[0]?.textContent).toContain("alpha › p1");
		expect(links[0]?.getAttribute("href")).toBe("/ui/w/alpha/p/orch/merge?project=p1#merge-2.1");
		expect(links[1]?.textContent).toContain("Beta pull");
		expect(links[1]?.textContent).toContain("beta › p4");
		expect(links[1]?.getAttribute("href")).toBe("/ui/w/beta/p/orch/merge?project=p4#merge-1.1");

		fireEvent.click(links[1] as HTMLAnchorElement);
		expect(localStorage.getItem("udl.orch.project:beta")).toBe("p4");
	});

	it("shows a guest only the lines of the project they are in", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "action", key: "A-1", title: "In my project", project: "mine" },
		]);
		render(<Bell ctx={fake.ctx} />);
		expect(await screen.findByLabelText("1 thing for you to do")).toBeTruthy();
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
			expect(screen.getByLabelText("2 questions wait for an answer")).toBeTruthy();
		});
		allowed = false;
		await act(async () => {
			document.dispatchEvent(new Event("visibilitychange"));
			await settle();
		});
		await waitFor(() => {
			expect(screen.getByLabelText("1 question waits for an answer")).toBeTruthy();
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
		await screen.findByLabelText("1 question waits for an answer");
		fireEvent.click(screen.getByLabelText("No notifications"));
		expect(screen.getByText("broken couldn't be read")).toBeTruthy();
		expect(screen.queryByText(/plain/)).toBeNull();
	});

	it("says there are no notifications at zero", async () => {
		const fake = withWorkspaces(["alpha"], () => []);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("No notifications"));
		expect(await screen.findByText("No notifications", { selector: "p" })).toBeTruthy();
		expect(screen.queryByText("No notifications", { selector: "li" })).toBeNull();
		fireEvent.click(screen.getByLabelText("No questions wait for an answer"));
		expect(screen.getByText("No questions wait for an answer", { selector: "p" })).toBeTruthy();
		expect(screen.queryByText("No questions wait for an answer", { selector: "li" })).toBeNull();
	});

	it("draws a title with markup as text", async () => {
		const title = "<b>bold</b> & <script>alert(1)</script>";
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "merge", key: "1.1", title, project: "p", task: "1.1" },
		]);
		const { container } = render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("1 notification"));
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
			expect(screen.getByLabelText("No questions wait for an answer")).toBeTruthy();
		});
		await act(async () => {
			fake.emitChange("orch_question", "project:p", "default");
			await settle();
		});
		await waitFor(() => {
			expect(screen.getByLabelText("1 question waits for an answer")).toBeTruthy();
		});
	});

	it("shows at most 30 lines and says how many more", async () => {
		const lines = Array.from({ length: 42 }, (_, index) => ({
			kind: "merge",
			key: `1.${index + 1}`,
			task: `1.${index + 1}`,
			title: `Pull ${index + 1}`,
			project: "p",
			since: `2026-12-26T00:${String(index).padStart(2, "0")}:00Z`,
		}));
		const fake = withWorkspaces(["alpha"], () => lines);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("42 notifications"));
		expect(screen.getByRole("link", { name: "and 12 more" }).getAttribute("href")).toBe(
			"/ui/w/alpha/p/orch/inbox?project=p",
		);
		expect(
			screen.getAllByRole("link").filter((one) => one.textContent?.includes("Pull ")),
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
		fireEvent.click(await screen.findByLabelText("2 notifications"));
		const taskLink = screen.getByRole("link", { name: /29\.1/ });
		expect(taskLink.getAttribute("href")).toBe("/ui/w/alpha/p/orch/tasks/29.1?project=udl");
		const questionLink = screen.getByRole("link", { name: /Sonnet answered on Q-1/ });
		expect(questionLink.getAttribute("href")).toBe("/ui/w/alpha/p/orch/questions/Q-1?project=udl");
	});
});

describe("45.42 the bell leaves out what has an icon of its own", () => {
	it("neither counts nor lists questions and to-dos", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "question", key: "Q-1", title: "A question", project: "p", blocking: true },
			{ kind: "action", key: "A-1", title: "A to-do", project: "p" },
			{ kind: "merge", key: "1.1", title: "A pull", project: "p", task: "1.1" },
		]);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("1 notification"));
		const panel = within(screen.getByRole("dialog", { name: "Notifications" }));
		expect(panel.getByText("A pull")).toBeTruthy();
		expect(panel.queryByText("A question")).toBeNull();
		expect(panel.queryByText("A to-do")).toBeNull();
	});

	it("wears no number when only questions and to-dos wait", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "question", key: "Q-1", title: "A question", project: "p" },
			{ kind: "action", key: "A-1", title: "A to-do", project: "p" },
		]);
		render(<Bell ctx={fake.ctx} />);
		await screen.findByLabelText("1 question waits for an answer");
		expect(screen.getByLabelText("1 thing for you to do")).toBeTruthy();
		const bell = screen.getByLabelText("No notifications");
		expect(bell.textContent).toBe("");
		fireEvent.click(bell);
		expect(screen.getByText("No notifications", { selector: "p" })).toBeTruthy();
	});

	it("shows a kind it doesn't know, rather than losing it", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "release", key: "R-1", title: "Something new", project: "p" },
		]);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("1 notification"));
		expect(screen.getByText("Something new")).toBeTruthy();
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

describe("45.28 the bell and questions icons, and the pop-out that lets long text out", () => {
	it("draws both as outline icons, each counting its own", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "question", key: "Q-1", title: "A question", project: "p" },
			{ kind: "action", key: "A-1", title: "A task", project: "p" },
			{ kind: "merge", key: "1.1", title: "A pull", project: "p", task: "1.1" },
		]);
		const { container } = render(<Bell ctx={fake.ctx} />);
		const bellButton = await screen.findByLabelText("1 notification");
		const questionsButton = screen.getByLabelText("1 question waits for an answer");
		expect(bellButton.textContent).not.toContain("🔔");
		expect(bellButton.querySelector("svg path")).not.toBeNull();
		expect(questionsButton.querySelector("svg path")).not.toBeNull();
		expect(questionsButton.querySelector("svg")?.getAttribute("stroke")).toBe("currentColor");
		expect(questionsButton.querySelector("svg")?.getAttribute("viewBox")).toBe("0 0 24 24");
		expect(container.textContent).not.toContain("🔔");
		expect(bellButton.textContent).toBe("1");
		expect(questionsButton.textContent).toBe("1");
	});

	it("shows no number at zero and keeps the questions icon", async () => {
		const fake = withWorkspaces(["alpha"], () => []);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("No questions wait for an answer")).toBeTruthy();
		});
		expect(screen.getByLabelText("No notifications")).toBeTruthy();
		const questionsButton = screen.getByLabelText("No questions wait for an answer");
		expect(questionsButton.querySelector("svg")).not.toBeNull();
		expect(questionsButton.querySelector("span[aria-hidden='true']")).toBeNull();
	});

	it("caps the shown number at 99+ but says the real count in its name", async () => {
		const lines = Array.from({ length: 120 }, (_, index) => ({
			kind: "question",
			key: `Q-${index + 1}`,
			title: `Question ${index + 1}`,
			project: "p",
			since: `2026-12-26T00:${String(index % 60).padStart(2, "0")}:00Z`,
		}));
		const fake = withWorkspaces(["alpha"], () => lines);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("120 questions wait for an answer")).toBeTruthy();
		});
		expect(screen.getAllByText("99+")).toHaveLength(1);
	});

	it("opens the questions pop-out with only questions, blocking first, and All questions for the chosen project", async () => {
		localStorage.setItem("udl.orch.project", "p3");
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "action", key: "A-1", title: "An action", project: "p1" },
			{
				kind: "question",
				key: "Q-new",
				title: "Newest question",
				project: "p2",
				since: "2026-12-26T11:00:00Z",
			},
			{
				kind: "question",
				key: "Q-block",
				title: "Blocking question",
				project: "p3",
				blocking: true,
				since: "2026-12-25T09:00:00Z",
			},
		]);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("2 questions wait for an answer")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("2 questions wait for an answer"));
		const links = screen.getAllByRole("link");
		expect(links.some((one) => one.textContent?.includes("An action"))).toBe(false);
		expect(links[0]?.textContent).toContain("Blocking question");
		expect(links[1]?.textContent).toContain("Newest question");
		expect(links[0]?.getAttribute("href")).toBe("/ui/w/alpha/p/orch/questions/Q-block?project=p3");
		expect(links[0]?.textContent).toContain("p3");
		expect(screen.getByRole("link", { name: "All questions" }).getAttribute("href")).toBe(
			"/ui/w/default/p/orch/questions?project=p3",
		);
		fireEvent.click(links[0] as HTMLAnchorElement);
		expect(localStorage.getItem("udl.orch.project:alpha")).toBe("p3");
		expect(screen.queryByRole("link", { name: "All questions" })).toBeNull();
		expect(document.activeElement).not.toBe(
			screen.getByLabelText("2 questions wait for an answer"),
		);
	});

	it("opening one pop-out closes the other, Escape and a click outside close it and return focus", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "question", key: "Q-1", title: "A question", project: "p" },
		]);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("1 question waits for an answer")).toBeTruthy();
		});
		const bellButton = screen.getByLabelText("No notifications");
		const questionsButton = screen.getByLabelText("1 question waits for an answer");
		fireEvent.click(bellButton);
		expect(screen.getByRole("link", { name: /The inbox/ })).toBeTruthy();
		fireEvent.click(questionsButton);
		expect(screen.queryByRole("link", { name: /The inbox/ })).toBeNull();
		expect(screen.getByRole("link", { name: "All questions" })).toBeTruthy();
		fireEvent.keyDown(document, { key: "Escape" });
		expect(screen.queryByRole("link", { name: "All questions" })).toBeNull();
		expect(document.activeElement).toBe(questionsButton);
		fireEvent.click(bellButton);
		expect(screen.getByRole("link", { name: /The inbox/ })).toBeTruthy();
		fireEvent.mouseDown(document.body);
		expect(screen.queryByRole("link", { name: /The inbox/ })).toBeNull();
		expect(document.activeElement).toBe(bellButton);
	});

	it("keeps long titles, unbroken paths, places and unread workspaces inside the pop-out", async () => {
		const longTitle = `A very long question title ${"x".repeat(120)}`;
		const longPath = "~/.local/share/udl-agents/move/setup-account.sh";
		const longWorkspace = `workspace-${"w".repeat(80)}`;
		const longProject = `project-${"p".repeat(80)}`;
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () =>
					new Response(JSON.stringify({ workspaces: [longWorkspace, "broken"] }), {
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
			if (workspace === "broken") {
				throw new Error("connection refused");
			}
			return {
				lines: [
					{ kind: "merge", key: "1.2", title: longTitle, project: longProject, task: "1.2" },
					{ kind: "merge", key: "1.3", title: longPath, project: longProject, task: "1.3" },
					{
						kind: "merge",
						key: "1.1",
						title: "A pull ready to merge",
						project: longProject,
						task: "1.1",
					},
				],
			};
		};
		const { container } = render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("3 notifications"));
		const panel = screen.getByRole("dialog", { name: "Notifications" });
		expect(panel.querySelector(".menu")).toBeNull();
		const title = screen.getByText(longTitle);
		expect(title.className).toContain("line-clamp-2");
		expect(title.className).toContain("[overflow-wrap:anywhere]");
		expect(title.getAttribute("title")).toBe(longTitle);
		const path = screen.getByText(longPath);
		expect(path.className).toContain("[overflow-wrap:anywhere]");
		const places = screen.getAllByText(`${longWorkspace} › ${longProject}`);
		expect(places.length).toBeGreaterThan(0);
		for (const place of places) {
			expect(place.className).toContain("truncate");
			expect(place.getAttribute("title")).toBe(`${longWorkspace} › ${longProject}`);
		}
		const failed = screen.getByText("broken couldn't be read");
		expect(failed.className).toContain("[overflow-wrap:anywhere]");
		expect(container.querySelector(".menu")).toBeNull();
	});
});

describe("45.36 actions have an icon of their own", () => {
	const ACTIONS: Line[] = [
		{ kind: "question", key: "Q-1", title: "A question", project: "p1" },
		{
			kind: "action",
			key: "A-1",
			title: "Older to-do",
			project: "p1",
			since: "2026-12-25T09:00:00Z",
		},
		{
			kind: "action",
			key: "A-2",
			title: "Newer to-do",
			project: "p2",
			since: "2026-12-26T09:00:00Z",
		},
	];

	it("stands right of the questions, and counts the actions of every workspace", async () => {
		const fake = withWorkspaces(["alpha", "beta"], (workspace) =>
			workspace === "alpha"
				? ACTIONS
				: [{ kind: "action", key: "A-1", title: "Beta to-do", project: "p9" }],
		);
		render(<Bell ctx={fake.ctx} />);
		const icon = await screen.findByLabelText("3 things for you to do");
		expect(icon.querySelector("svg")?.getAttribute("stroke")).toBe("currentColor");
		expect(icon.textContent).toBe("3");
		expect(screen.getAllByRole("button").map((one) => one.getAttribute("aria-label"))).toEqual([
			"No notifications",
			"1 question waits for an answer",
			"3 things for you to do",
		]);
	});

	it("opens a list of actions only, each in its own workspace and project", async () => {
		localStorage.setItem("udl.orch.project", "p1");
		const fake = withWorkspaces(["default", "beta"], (workspace) =>
			workspace === "default"
				? ACTIONS
				: [{ kind: "action", key: "A-7", title: "Beta to-do", project: "p9" }],
		);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("3 things for you to do"));
		const panel = within(screen.getByRole("dialog", { name: "To action" }));
		const links = panel.getAllByRole("link");
		expect(links.map((one) => one.getAttribute("href"))).toEqual([
			"/ui/w/default/p/orch/actions?project=p2#A-2",
			"/ui/w/default/p/orch/actions?project=p1#A-1",
			"/ui/w/beta/p/orch/actions?project=p9#A-7",
			"/ui/w/default/p/orch/actions?project=p1",
		]);
		expect(links[2]?.textContent).toContain("beta › p9");
		expect(links[3]?.textContent).toBe("All actions");
		fireEvent.click(links[2] as HTMLAnchorElement);
		expect(localStorage.getItem("udl.orch.project:beta")).toBe("p9");
	});

	it("says so when there is nothing to do, and wears no number", async () => {
		const fake = withWorkspaces(["alpha"], () => [
			{ kind: "question", key: "Q-1", title: "A question", project: "p1" },
		]);
		render(<Bell ctx={fake.ctx} />);
		await screen.findByLabelText("1 question waits for an answer");
		const icon = screen.getByLabelText("Nothing for you to do");
		expect(icon.textContent).toBe("");
		fireEvent.click(icon);
		expect(screen.getByText("Nothing for you to do")).toBeTruthy();
	});

	it("lists 30, says how many more, and names a workspace it couldn't read", async () => {
		const fake = withWorkspaces(["alpha", "broken"], (workspace) => {
			if (workspace === "broken") {
				throw new Error("connection refused");
			}
			return Array.from({ length: 31 }, (_, index) => ({
				kind: "action",
				key: `A-${index}`,
				title: `To-do ${index}`,
				project: "p",
			}));
		});
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByLabelText("31 things for you to do"));
		const panel = within(screen.getByRole("dialog", { name: "To action" }));
		expect(panel.getAllByText(/^To-do /)).toHaveLength(30);
		expect(panel.getByRole("link", { name: "and 1 more" }).getAttribute("href")).toBe(
			"/ui/w/default/p/orch/actions",
		);
		expect(panel.getByText("broken couldn't be read")).toBeTruthy();
	});

	it("takes an action away when it is finished, without a reload", async () => {
		const fake = withWorkspaces(["default"], () => [
			{ kind: "action", key: "A-1", title: "A to-do", project: "p" },
		]);
		render(<Bell ctx={fake.ctx} />);
		await screen.findByLabelText("1 thing for you to do");
		act(() => {
			hideWaiting("action", "A-1", "p");
		});
		expect(screen.getByLabelText("Nothing for you to do")).toBeTruthy();
	});
});

describe("45.57 a chat that asks for permission", () => {
	const CHAT = "0b9a1f8e-4d4a-4f0e-9b2a-6f8d3c2e1a90";
	const asks: Line = {
		kind: "permission",
		key: CHAT,
		title: "A chat asks to use Bash: The night report",
		project: "",
		blocking: true,
	};

	/** What this browser opens the chat panel on, in `workspace`. */
	function remembered(workspace: string): string | null {
		return localStorage.getItem(
			workspace === "default" ? "udl.orch.chat" : `udl.orch.chat:${workspace}`,
		);
	}

	afterEach(() => {
		window.history.replaceState(null, "", "/");
	});

	it("counts at the bell, without the chat's id, and leads to the chat's own workspace", async () => {
		window.history.replaceState(null, "", "/ui/w/beta/p/orch/board");
		const fake = withWorkspaces(["alpha", "beta"], (workspace) =>
			workspace === "alpha" ? [asks] : [],
		);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByRole("button", { name: "1 notification" }));

		const line = within(screen.getByRole("dialog", { name: "Notifications" })).getByRole("link", {
			name: /A chat asks to use Bash/,
		});
		expect(line.textContent).not.toContain(CHAT);
		expect(line.textContent).toContain("alpha");
		expect(line.getAttribute("href")).toBe(`/ui/w/alpha/p/orch/inbox#chat-${CHAT}`);
		// (Another workspace's chat is that page's to open.)
		fireEvent.click(line);
		expect(fake.openedPanels).toEqual([]);
	});

	it("opens the chat beside the page it is asked on, in the same workspace", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		const fake = withWorkspaces(["alpha"], () => [asks]);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByRole("button", { name: "1 notification" }));

		const line = screen.getByRole("link", { name: /A chat asks to use Bash/ });
		expect(fireEvent.click(line)).toBe(false); // (the page stays)
		expect(fake.openedPanels).toEqual(["orch/chat"]);
		expect(remembered("alpha")).toBe(CHAT);
	});

	it("follows the link as it is when it is asked for in another tab", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/board");
		const fake = withWorkspaces(["alpha"], () => [asks]);
		render(<Bell ctx={fake.ctx} />);
		fireEvent.click(await screen.findByRole("button", { name: "1 notification" }));

		const line = screen.getByRole("link", { name: /A chat asks to use Bash/ });
		expect(fireEvent.click(line, { ctrlKey: true })).toBe(true);
		expect(fake.openedPanels).toEqual([]);
	});

	it("opens the chat its address names, once", async () => {
		window.history.replaceState(null, "", `/ui/w/alpha/p/orch/inbox?project=udl#chat-${CHAT}`);
		const fake = withWorkspaces(["alpha"], () => []);
		render(<Bell ctx={fake.ctx} />);

		await waitFor(() => expect(fake.openedPanels).toEqual(["orch/chat"]));
		expect(remembered("alpha")).toBe(CHAT);
		expect(window.location.hash).toBe("");
		expect(window.location.search).toBe("?project=udl");
	});

	it("leaves another address as it is", async () => {
		window.history.replaceState(null, "", "/ui/w/alpha/p/orch/inbox#chat-not-an-id");
		const fake = withWorkspaces(["alpha"], () => []);
		render(<Bell ctx={fake.ctx} />);
		await settle();
		expect(fake.openedPanels).toEqual([]);
		expect(window.location.hash).toBe("#chat-not-an-id");
	});

	it("comes and goes with the chat's own changes, also from another workspace", async () => {
		window.history.replaceState(null, "", "/ui/w/beta/");
		let waits: Line[] = [];
		const fake = withWorkspaces(["alpha", "beta"], (workspace) =>
			workspace === "alpha" ? waits : [],
		);
		render(<Bell ctx={fake.ctx} />);
		await screen.findByRole("button", { name: "No notifications" });

		waits = [asks];
		act(() => {
			fake.emitChange("orch_chat_permission", "user:kim", "alpha");
		});
		await screen.findByRole("button", { name: "1 notification" });

		waits = [];
		act(() => {
			fake.emitChange("orch_chat_permission", "user:kim", "alpha");
		});
		await screen.findByRole("button", { name: "No notifications" });
	});
});
