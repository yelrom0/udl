import { render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import type { OpenTask } from "../model";
import { OpenTasks, waitWords } from "./openTasks";

const NOW = Date.parse("2026-12-25T03:00:00Z");

function task(over: Partial<OpenTask> = {}): OpenTask {
	return {
		project: "udl",
		key: "57.3",
		title: "Touches",
		state: "waiting",
		waits_for: "tests",
		since: "2026-12-25T02:56:00Z",
		job: "job-1",
		pull: "https://github.com/yelrom0/udl/pull/9",
		stacked_on: null,
		...over,
	};
}

describe("waitWords", () => {
	it("says what a task waits for and how long", () => {
		expect(waitWords(task(), NOW)).toBe("local tests, 4 min");
		expect(waitWords(task({ waits_for: "ci", since: "2026-12-25T02:48:00Z" }), NOW)).toBe(
			"GitHub's checks, 12 min",
		);
		expect(waitWords(task({ waits_for: "bot", since: null }), NOW)).toBe("the review");
		expect(waitWords(task({ state: "working" }), NOW)).toBe("working");
		expect(waitWords(task({ state: "idle" }), NOW)).toBe("not running");
		expect(waitWords(task({ state: "set_aside", since: "2026-12-25T02:59:00Z" }), NOW)).toBe(
			"set aside, 1 min",
		);
		for (const [waits, words] of [
			["tests", "local tests"],
			["ci", "GitHub's checks"],
			["bot", "the review"],
			["manager", "its manager"],
			["answer", "an answer"],
			["limit", "its quota"],
			[null, "waiting"],
		] as const) {
			expect(waitWords(task({ waits_for: waits, since: "2026-12-25T02:56:00Z" }), NOW)).toBe(
				`${words}, 4 min`,
			);
		}
		expect(waitWords(task({ waits_for: "ci", since: "2026-12-25T00:00:00Z" }), NOW)).toBe(
			"GitHub's checks, 3 h",
		);
		expect(waitWords(task({ waits_for: "ci", since: "2026-12-23T00:00:00Z" }), NOW)).toBe(
			"GitHub's checks, 2 d",
		);
		expect(waitWords(task({ since: "not a date" }), NOW)).toBe("local tests");
		expect(waitWords(task({ since: "2026-12-25T02:59:30Z" }), NOW)).toBe("local tests, 1 min");
	});
});

describe("OpenTasks", () => {
	beforeEach(() => {
		window.history.replaceState({}, "", "/ui/agents");
	});

	afterEach(() => {
		window.history.replaceState({}, "", "/");
	});

	it("draws nothing when the agent holds no open task", () => {
		const { container } = render(<OpenTasks label="Open tasks" tasks={[]} />);
		expect(container.innerHTML).toBe("");
		expect(screen.queryByRole("list", { name: "Open tasks" })).toBeNull();
	});

	it("keeps the page's workspace in task and job output links", () => {
		window.history.replaceState({}, "", "/ui/w/team/agents");
		render(<OpenTasks label="Open tasks" tasks={[task()]} />);
		expect(screen.getByRole("link", { name: "57.3" }).getAttribute("href")).toBe(
			"/ui/w/team/p/orch/tasks/57.3",
		);
		expect(screen.getByRole("link", { name: "job output" }).getAttribute("href")).toBe(
			"/ui/w/team/p/orch/tasks/57.3#tests",
		);
	});

	it("draws each open task with its job and pull links", () => {
		const now = Date.now();
		const live = task({ since: new Date(now - 4 * 60_000).toISOString() });
		render(<OpenTasks label="Open tasks" tasks={[live]} />);
		expect(screen.getByText("local tests, 4 min")).toBeTruthy();
		expect(screen.getByRole("link", { name: "job output" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/57.3#tests",
		);
		expect(screen.getByRole("link", { name: "pull" }).getAttribute("href")).toBe(
			"https://github.com/yelrom0/udl/pull/9",
		);
	});
});
