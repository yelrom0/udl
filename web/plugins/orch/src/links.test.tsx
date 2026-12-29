import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { gateHref, OpenTaskLine } from "./agents/openTasks";
import { threadOf } from "./inbox/questions";
import { KeyLink } from "./keyLink";
import { LinkChip } from "./linkChip";
import type { OpenTask } from "./model";
import { setProjectCount } from "./stores/project";
import { type WaitingLine, waitingHref } from "./waiting";

afterEach(() => {
	setProjectCount(0);
	window.history.replaceState({}, "", "/");
});

const task: OpenTask = {
	project: "platform",
	key: "29.2",
	title: "A task",
	state: "working",
	waits_for: null,
	since: null,
	job: null,
	pull: null,
	stacked_on: null,
};

describe("every link names its workspace and its project with three projects (45.39)", () => {
	it("draws plugin links with both in the address, except workspace-only agents", () => {
		setProjectCount(3);
		window.history.replaceState({}, "", "/ui/w/acme/p/orch/inbox");
		const table = [
			"/ui/w/acme/p/orch/tasks/29.2?project=platform",
			"/ui/w/acme/p/orch/features/29?project=platform",
			"/ui/w/acme/p/orch/questions/Q-8?project=platform",
			"/ui/w/acme/p/orch/tasks/29.2?project=platform#tests",
		];
		render(
			<>
				<KeyLink kind="task" label="29.2" project="platform" />
				<KeyLink kind="feature" label="29" project="platform" />
				<KeyLink kind="question" label="Q-8" project="platform" />
				<LinkChip kind="task" url="udl:task/platform/29.2" />
				<LinkChip kind="feature" url="udl:feature/platform/29" />
				<LinkChip kind="question" url="udl:question/platform/Q-8" />
				<a href={threadOf("Q-8", "platform")}>thread</a>
				<a href={gateHref("29.2", "platform")}>gate</a>
				<OpenTaskLine task={task} now={0} />
			</>,
		);
		const hrefs = screen.getAllByRole("link").map((one) => one.getAttribute("href"));
		for (const href of table) {
			expect(hrefs).toContain(href);
		}
	});

	it("keeps workspace-only links short, as the known exception", () => {
		setProjectCount(3);
		window.history.replaceState({}, "", "/ui/w/acme/p/orch/inbox");
		expect(threadOf("Q-8", "")).toBe("/ui/w/acme/p/orch/questions/Q-8");
	});

	it("gives every bell line its workspace and project", () => {
		setProjectCount(3);
		const line = (kind: string, owner: string | null = null): WaitingLine => ({
			workspace: "acme",
			kind,
			key: "Q-8",
			title: "A thing",
			project: "platform",
			blocking: false,
			since: null,
			task: "29.2",
			owner_kind: owner,
		});
		expect(waitingHref(line("question"))).toBe("/ui/w/acme/p/orch/questions/Q-8?project=platform");
		expect(waitingHref(line("merge"))).toBe("/ui/w/acme/p/orch/merge?project=platform#merge-29.2");
		expect(waitingHref(line("action"))).toBe("/ui/w/acme/p/orch/actions?project=platform#Q-8");
		expect(waitingHref(line("answer", "task"))).toBe(
			"/ui/w/acme/p/orch/tasks/Q-8?project=platform",
		);
		setProjectCount(1);
		expect(waitingHref(line("question"))).toBe("/ui/w/acme/p/orch/questions/Q-8?project=platform");
	});
});
