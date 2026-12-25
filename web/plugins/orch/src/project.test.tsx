import { act, renderHook, waitFor } from "@testing-library/react";
import type { JsonValue } from "@udl/ui-sdk";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { useKeys, usePageProject } from "./hooks";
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

	it("says when there is no project at all, and when the list could not be read", async () => {
		const empty = fakeCtx(() => ({ projects: [] }));
		const none = renderHook(() => usePageProject(empty.ctx, "board", {}));
		await waitFor(() => {
			expect(none.result.current.loaded).toBe(true);
		});
		expect(none.result.current.project).toBe("");
		expect(none.result.current.error).toBe("There is no project to work in yet.");

		const failing = fakeCtx(() => {
			throw new Error("the database is closed");
		});
		const failed = renderHook(() => usePageProject(failing.ctx, "board", {}));
		await waitFor(() => {
			expect(failed.result.current.loaded).toBe(true);
		});
		expect(failed.result.current.error).toContain("the database is closed");
		expect(failed.result.current.project).toBe("");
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
});
