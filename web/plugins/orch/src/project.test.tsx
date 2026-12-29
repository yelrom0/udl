import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { JsonValue } from "@udl/ui-sdk";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useKeys, useLocatedProject, usePageProject } from "./hooks";
import { LocatedChoice } from "./located";
import {
	chooseProject,
	needsProject,
	projectsOf,
	selectedProject,
	subscribeProject,
} from "./stores/project";
import { fakeCtx, settle } from "./testing/fake";

const TWO = {
	projects: [
		{ name: "zebra", title: "Zebra work" },
		{ name: "alpha", title: "Alpha work" },
	],
};

beforeEach(() => {
	localStorage.clear();
	window.history.replaceState(null, "", "/ui/p/orch/board");
});

afterEach(() => {
	localStorage.clear();
	window.history.replaceState(null, "", "/ui/p/orch/board");
});

describe("the chosen project (45.12)", () => {
	it("is kept under the workspace's own key, with the plain key for the default workspace", () => {
		chooseProject("alpha");
		expect(selectedProject()).toBe("alpha");
		expect(localStorage.getItem("udl.orch.project")).toBe("alpha");

		window.history.replaceState(null, "", "/ui/w/acme/p/orch/board");
		expect(selectedProject()).toBe("");
		chooseProject("zebra");
		expect(localStorage.getItem("udl.orch.project:acme")).toBe("zebra");
		expect(selectedProject()).toBe("zebra");

		window.history.replaceState(null, "", "/ui/w/default/p/orch/board");
		expect(selectedProject()).toBe("alpha");
	});

	it("uses a choice the browser's store refused, even when the store still holds an older one", () => {
		const original = Object.getOwnPropertyDescriptor(window, "localStorage");
		const refusing = {
			getItem: (key: string) => (key === "udl.orch.project" ? "alpha" : null),
			setItem: () => {
				throw new Error("full");
			},
			removeItem: () => {
				throw new Error("refused");
			},
		};
		Object.defineProperty(window, "localStorage", { configurable: true, value: refusing });
		try {
			chooseProject("zebra");
			expect(selectedProject()).toBe("zebra");
			chooseProject("");
			expect(selectedProject()).toBe("");
		} finally {
			Object.defineProperty(window, "localStorage", original as PropertyDescriptor);
		}
	});

	it("keeps a choice the store refused to this workspace alone", () => {
		const original = Object.getOwnPropertyDescriptor(window, "localStorage");
		const refusing = {
			getItem: () => {
				throw new Error("refused");
			},
			setItem: () => {
				throw new Error("refused");
			},
			removeItem: () => {
				throw new Error("refused");
			},
		};
		Object.defineProperty(window, "localStorage", { configurable: true, value: refusing });
		try {
			window.history.replaceState(null, "", "/ui/w/acme/p/orch/board");
			chooseProject("zebra");
			expect(selectedProject()).toBe("zebra");
			window.history.replaceState(null, "", "/ui/w/beta/p/orch/board");
			expect(selectedProject()).toBe("");
			window.history.replaceState(null, "", "/ui/w/acme/p/orch/board");
			expect(selectedProject()).toBe("zebra");
		} finally {
			Object.defineProperty(window, "localStorage", original as PropertyDescriptor);
		}
	});

	it("forgets a choice and tells its listeners", () => {
		let told = 0;
		const stop = subscribeProject(() => {
			told += 1;
		});
		chooseProject("alpha");
		chooseProject("");
		stop();
		chooseProject("zebra");
		expect(told).toBe(2);
		expect(selectedProject()).toBe("zebra");
	});

	it("sorts projects by name, skips nameless ones, and falls back to the name for a title", () => {
		expect(
			projectsOf({
				projects: [{ name: "zebra" }, { title: "No name" }, { name: "alpha", title: "Alpha" }],
			}),
		).toEqual([
			{ name: "alpha", title: "Alpha" },
			{ name: "zebra", title: "zebra" },
		]);
		expect(projectsOf(null)).toEqual([]);
	});
});

describe("the pages that need a project (45.12)", () => {
	it("leaves a task's, a feature's and an agent's page to say what they are of", () => {
		expect(needsProject("tasks/$key")).toBe(false);
		expect(needsProject("features/$key")).toBe(false);
		expect(needsProject("agents/$name")).toBe(false);
	});

	it("has every other page work in a project", () => {
		for (const path of [
			"inbox",
			"board",
			"progress",
			"search",
			"questions",
			"questions/$key",
			"merge",
			"actions",
			"agents",
		]) {
			expect([path, needsProject(path)]).toEqual([path, true]);
		}
	});
});

describe("useLocatedProject (45.39)", () => {
	const THREE = {
		projects: [
			{ name: "alpha", title: "Alpha" },
			{ name: "beta", title: "Beta" },
			{ name: "platform", title: "Platform" },
		],
	};

	it("opens a key found in the third project there, and writes it into the address and choice", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") return THREE;
			if (name === "orch_locate") {
				return { found: [{ project: "platform", key: "1.1", title: "A task" }] };
			}
			return {};
		});
		const { result } = renderHook(() =>
			useLocatedProject(fake.ctx, "task", "1.1", { project: "alpha" }, true),
		);
		await waitFor(() => {
			expect(result.current.project).toBe("platform");
		});
		expect(result.current.choosing).toBe(false);
		expect(window.location.search).toBe("?project=platform");
		expect(selectedProject()).toBe("platform");
	});

	it("reads the address's project at once without asking locate", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") return THREE;
			if (name === "orch_locate") return { found: [] };
			return {};
		});
		const { result } = renderHook(() =>
			useLocatedProject(fake.ctx, "task", "1.1", { project: "alpha" }),
		);
		expect(result.current.project).toBe("alpha");
		expect(result.current.loaded).toBe(true);
		await Promise.resolve();
		expect(fake.calls.some((one) => one.name === "orch_locate")).toBe(false);
	});

	it("shows a choice when a key is found in more than one project", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") return THREE;
			if (name === "orch_locate") {
				return {
					found: [
						{ project: "alpha", key: "1.1", title: "One" },
						{ project: "beta", key: "1.1", title: "Two" },
					],
				};
			}
			return {};
		});
		const { result } = renderHook(() => useLocatedProject(fake.ctx, "task", "1.1", {}));
		await waitFor(() => {
			expect(result.current.choosing).toBe(true);
		});
		expect(result.current.matches.map((one) => one.project)).toEqual(["alpha", "beta"]);
	});

	it("shows a choice and opens the picked project", () => {
		const fake = fakeCtx(() => THREE);
		render(
			<LocatedChoice
				ctx={fake.ctx}
				kind="task"
				matches={[
					{ project: "alpha", title: "alpha" },
					{ project: "beta", title: "Beta" },
				]}
			/>,
		);
		expect(screen.getByRole("button", { name: "alpha" })).toBeTruthy();
		fireEvent.click(screen.getByRole("button", { name: "beta — Beta" }));
		expect(selectedProject()).toBe("beta");
	});

	it("keeps the address short and asks nothing when there is one project", async () => {
		const fake = fakeCtx(() => ({ projects: [{ name: "only", title: "Only" }] }));
		const { result } = renderHook(() => useLocatedProject(fake.ctx, "task", "1.1", {}));
		await waitFor(() => {
			expect(result.current.project).toBe("only");
		});
		expect(fake.calls.some((one) => one.name === "orch_locate")).toBe(false);
		expect(window.location.search).toBe("");
	});
});

describe("usePageProject (45.12)", () => {
	it("takes the project in the address first, even when another was chosen", async () => {
		chooseProject("alpha");
		const fake = fakeCtx(() => TWO);
		const { result } = renderHook(() => usePageProject(fake.ctx, "board", { project: "zebra" }));
		await waitFor(() => {
			expect(result.current.loaded).toBe(true);
		});
		expect(result.current.project).toBe("zebra");
		expect(result.current.projects.map((one) => one.name)).toEqual(["alpha", "zebra"]);
		expect(result.current.error).toBeNull();
		// (The address already named it: it is left as it is.)
		expect(window.location.search).toBe("");
	});

	it("uses the chosen project, writes it into the address without a history step, and follows a new choice", async () => {
		chooseProject("zebra");
		const fake = fakeCtx(() => TWO);
		const before = window.history.length;
		const { result } = renderHook(() => usePageProject(fake.ctx, "board", {}, true));
		await waitFor(() => {
			expect(result.current.project).toBe("zebra");
		});
		expect(window.location.search).toBe("?project=zebra");
		expect(window.history.length).toBe(before);

		act(() => {
			chooseProject("alpha");
		});
		expect(result.current.project).toBe("alpha");
		expect(window.location.search).toBe("?project=alpha");
	});

	it("uses the only project when none was chosen, and leaves the address without it", async () => {
		const fake = fakeCtx(() => ({ projects: [{ name: "only", title: "Only" }] }));
		const { result } = renderHook(() => usePageProject(fake.ctx, "inbox", {}));
		await waitFor(() => {
			expect(result.current.project).toBe("only");
		});
		expect(window.location.search).toBe("");
	});

	it("uses the first project by name when there are several and none was chosen", async () => {
		const fake = fakeCtx(() => TWO);
		const { result } = renderHook(() => usePageProject(fake.ctx, "merge", {}, true));
		await waitFor(() => {
			expect(result.current.project).toBe("alpha");
		});
		expect(window.location.search).toBe("?project=alpha");
	});

	it("skips a chosen project that is gone or not the person's, and falls back to the first", async () => {
		chooseProject("gone");
		const fake = fakeCtx(() => TWO);
		const { result } = renderHook(() => usePageProject(fake.ctx, "questions", {}));
		await waitFor(() => {
			expect(result.current.project).toBe("alpha");
		});
		expect(result.current.error).toBeNull();
	});

	it("says one sentence for a project in the address that is gone, without repeating its name", async () => {
		const fake = fakeCtx(() => TWO);
		const { result } = renderHook(() => usePageProject(fake.ctx, "board", { project: "secret" }));
		await waitFor(() => {
			expect(result.current.loaded).toBe(true);
		});
		expect(result.current.project).toBe("");
		expect(result.current.error).toBe("That project isn't available. Choose another project.");
		expect(result.current.error).not.toContain("secret");
		expect(result.current.projects.map((one) => one.name)).toEqual(["alpha", "zebra"]);
		expect(window.location.search).toBe("");
	});

	it("says there is no project with none, and when the list could not be read with an error", async () => {
		const empty = fakeCtx(() => ({ projects: [] }));
		const none = renderHook(() => usePageProject(empty.ctx, "board", {}));
		await waitFor(() => {
			expect(none.result.current.loaded).toBe(true);
		});
		expect(none.result.current.project).toBe("");
		expect(none.result.current.none).toBe(true);
		expect(none.result.current.error).toBeNull();
		none.unmount();

		const failing = fakeCtx(() => {
			throw new Error("the database is closed");
		});
		const failed = renderHook(() => usePageProject(failing.ctx, "board", {}));
		await waitFor(() => {
			expect(failed.result.current.loaded).toBe(true);
		});
		expect(failed.result.current.error).toContain("the database is closed");
		expect(failed.result.current.project).toBe("");
		expect(failed.result.current.none).toBe(false);
	});

	it("reads nothing for a task's, a feature's or an agent's page", () => {
		const fake = fakeCtx(() => {
			throw new Error("should not be asked");
		});
		for (const path of ["tasks/$key", "features/$key", "agents/$name"]) {
			const { result } = renderHook(() => usePageProject(fake.ctx, path, {}));
			expect(result.current).toMatchObject({ needed: false, project: "", error: null });
		}
		expect(fake.calls).toHaveLength(0);
	});

	it("does not write the project into the address by default (useKeys on pages without one)", async () => {
		chooseProject("zebra");
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return TWO;
			}
			return { tasks: [], features: [], questions: [] };
		});
		for (const address of [
			"/ui/w/acme/settings?tab=one",
			"/ui/w/acme/p/orch/tasks/1.1",
			"/ui/w/acme/p/other/page?keep=yes",
		]) {
			window.history.replaceState(null, "", address);
			const { result, unmount } = renderHook(() => useKeys(fake.ctx));
			await waitFor(() => {
				expect(fake.calls.some((one) => one.name === "orch_list_projects")).toBe(true);
			});
			await settle();
			expect(`${window.location.pathname}${window.location.search}`).toBe(address);
			expect(result.current).toEqual([]);
			unmount();
		}
	});

	it("writes the address's project when asked to, but leaves another page's address alone", async () => {
		window.history.replaceState(null, "", "/ui/w/acme/p/orch/board");
		chooseProject("zebra");
		const fake = fakeCtx(() => TWO);
		const { result } = renderHook(() => usePageProject(fake.ctx, "board", {}, true));
		await waitFor(() => {
			expect(result.current.project).toBe("zebra");
		});
		expect(window.location.search).toBe("?project=zebra");

		window.history.replaceState(null, "", "/ui/w/acme/p/orch/tasks/1.1?project=alpha");
		const task = renderHook(() =>
			usePageProject(fake.ctx, "tasks/$key", { project: "alpha" }, true),
		);
		expect(task.result.current).toMatchObject({ needed: false, project: "" });
		expect(window.location.search).toBe("?project=alpha");
	});

	it("ignores a late answer for the list it no longer waits for", async () => {
		let answerFirst: ((value: JsonValue) => void) | undefined;
		const first = fakeCtx(
			() =>
				new Promise<JsonValue>((resolve) => {
					answerFirst = resolve;
				}),
		);
		const second = fakeCtx(() => ({ projects: [{ name: "two", title: "Two" }] }));
		const { result, rerender } = renderHook(
			({ ctx }: { ctx: typeof first.ctx }) => usePageProject(ctx, "board", {}),
			{ initialProps: { ctx: first.ctx } },
		);
		rerender({ ctx: second.ctx });
		await waitFor(() => {
			expect(result.current.project).toBe("two");
		});
		act(() => {
			answerFirst?.({ projects: [{ name: "one", title: "One" }] });
		});
		await settle();
		expect(result.current.project).toBe("two");
		expect(result.current.projects.map((one) => one.name)).toEqual(["two"]);
	});

	it("reads the list again when a project changes, and keeps the old one until the answer", async () => {
		let calls = 0;
		let answer: ((value: JsonValue) => void) | undefined;
		const fake = fakeCtx(() => {
			calls += 1;
			if (calls === 1) {
				return TWO;
			}
			return new Promise<JsonValue>((resolve) => {
				answer = resolve;
			});
		});
		const { result } = renderHook(() => usePageProject(fake.ctx, "board", {}));
		await waitFor(() => {
			expect(result.current.projects.map((one) => one.name)).toEqual(["alpha", "zebra"]);
		});
		act(() => {
			fake.emitChange("orch_project");
		});
		await waitFor(() => {
			expect(calls).toBe(2);
		});
		expect(result.current.projects.map((one) => one.name)).toEqual(["alpha", "zebra"]);
		act(() => {
			answer?.({ projects: [{ name: "beta", title: "Beta" }] });
		});
		await waitFor(() => {
			expect(result.current.projects.map((one) => one.name)).toEqual(["beta"]);
		});
	});

	it("forgets the old workspace's list after a workspace change", async () => {
		let calls = 0;
		const fake = fakeCtx(() => {
			calls += 1;
			return calls === 1
				? { projects: [{ name: "acme-project", title: "Acme" }] }
				: { projects: [{ name: "beta-project", title: "Beta" }] };
		});
		window.history.replaceState(null, "", "/ui/w/acme/p/orch/board");
		const { result, rerender } = renderHook(
			({ workspace }: { workspace: string }) => {
				window.history.replaceState(null, "", `/ui/w/${workspace}/p/orch/board`);
				return usePageProject(fake.ctx, "board", {});
			},
			{ initialProps: { workspace: "acme" } },
		);
		await waitFor(() => {
			expect(result.current.projects.map((one) => one.name)).toEqual(["acme-project"]);
		});
		rerender({ workspace: "beta" });
		await waitFor(() => {
			expect(result.current.projects.map((one) => one.name)).toEqual(["beta-project"]);
		});
		expect(result.current.projects.map((one) => one.name)).not.toContain("acme-project");
	});

	it("keeps a choice in memory for this tab when the browser store refuses", () => {
		const original = Object.getOwnPropertyDescriptor(window, "localStorage");
		const refusing = {
			getItem: () => {
				throw new Error("refused");
			},
			setItem: () => {
				throw new Error("refused");
			},
			removeItem: () => {
				throw new Error("refused");
			},
		};
		Object.defineProperty(window, "localStorage", { configurable: true, value: refusing });
		try {
			chooseProject("zebra");
			expect(selectedProject()).toBe("zebra");
			chooseProject("");
			expect(selectedProject()).toBe("");
		} finally {
			Object.defineProperty(window, "localStorage", original as PropertyDescriptor);
		}
	});
});
