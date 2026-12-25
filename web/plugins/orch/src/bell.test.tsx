/**
 * The notification bell (29.16): how many things wait on a person — open questions (the blocking
 * ones first), To action items that are due, and pulls Ready to merge — with no badge at zero,
 * and a dropdown grouped by kind whose items link to their pages.
 */

import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Bell } from "./bell";
import { fakeCtx, settle } from "./testing/fake";

const INBOX = {
	project: "udl",
	merge: {
		project: "udl",
		auto_merge: false,
		merger: null,
		ready: [
			{
				task: "29.2",
				title: "A pull",
				number: 7,
				repo: "yelrom0/udl",
				url: "https://github.com/yelrom0/udl/pull/7",
			},
		],
		coming: [],
		held: [],
		done: [],
	},
	questions: [
		{ key: "Q-2", project: "udl", title: "Which one?", state: "open", blocking: false },
		{ key: "Q-1", project: "udl", title: "The blocker", state: "open", blocking: true },
	],
	actions: [{ key: "A-1", title: "A due one", when: "now", task: "29.1" }],
	agents: [],
	updated_at: "2026-11-30T00:00:00Z",
};

describe("the bell", () => {
	it("wears the count of what waits on a person", async () => {
		const fake = fakeCtx(() => INBOX);

		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("4 things wait on you")).toBeTruthy();
		});
		expect(screen.getByText("4").textContent).toBe("4");
	});

	it("wears no badge at zero", async () => {
		const empty = {
			...INBOX,
			merge: { ...INBOX.merge, ready: [] },
			questions: [],
			actions: [],
		};
		const fake = fakeCtx(() => empty);

		const { container } = render(<Bell ctx={fake.ctx} />);
		await settle();
		await waitFor(() => {
			expect(screen.getByLabelText("Nothing waits on you")).toBeTruthy();
		});
		expect(container.querySelector(".badge")).toBeNull();
	});

	it("groups the list by kind, and links each item to its page", async () => {
		const fake = fakeCtx(() => INBOX);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("4 things wait on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("4 things wait on you"));

		expect(screen.getByRole("heading", { name: "Questions" })).toBeTruthy();
		expect(screen.getByRole("heading", { name: "To action" })).toBeTruthy();
		expect(screen.getByRole("heading", { name: "Ready to merge" })).toBeTruthy();
		const link = screen.getByRole("link", { name: /Q-1/ }) as HTMLAnchorElement;
		expect(link.getAttribute("href")).toBe("/ui/p/orch/questions/Q-1");
		expect(screen.getByRole("link", { name: "The inbox" })).toBeTruthy();
	});

	it("counts the same open questions the nav's Q&A badge does (29.7)", async () => {
		const fake = fakeCtx(() => ({
			...INBOX,
			questions: [
				...INBOX.questions,
				{ key: "Q-3", project: "udl", title: "Answered", state: "answered", blocking: false },
			],
		}));

		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("4 things wait on you")).toBeTruthy();
		});

		// (The inbox store sets the nav's count from the open questions; the bell counts the
		// same ones — the answered one is not counted by either.)
		expect(fake.navCounts).toContainEqual({ route: "questions", count: 2 });
	});

	it("counts mention answers and links a task's answer to the task", async () => {
		const fake = fakeCtx(() => ({
			...INBOX,
			answers: [
				{
					run: "r1",
					note: "n1",
					answer_note: "n2",
					project: "udl",
					owner_kind: "task",
					owner_key: "29.1",
					name: "Opus",
					at: "2026-11-30T00:00:00Z",
				},
				{
					run: "r2",
					note: "n3",
					answer_note: "n4",
					project: "udl",
					owner_kind: "question",
					owner_key: "Q-1",
					name: "Sonnet",
					at: "2026-11-30T00:00:00Z",
				},
			],
		}));
		render(<Bell ctx={fake.ctx} />);
		await settle();
		expect(screen.getByLabelText("6 things wait on you")).toBeTruthy();
		fireEvent.click(screen.getByLabelText("6 things wait on you"));
		expect(screen.getByRole("heading", { name: "Answers" })).toBeTruthy();
		const links = screen.getAllByRole("link", { name: /29\.1/ });
		expect(links.some((one) => one.getAttribute("href") === "/ui/p/orch/tasks/29.1")).toBe(true);
		expect(screen.getByText("Sonnet answered on Q-1")).toBeTruthy();
	});

	it("links a to-action item to its task, and a pull to its page", async () => {
		const fake = fakeCtx(() => INBOX);
		render(<Bell ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByLabelText("4 things wait on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("4 things wait on you"));

		expect(screen.getByRole("link", { name: /29.1/ })).toBeTruthy();
		const pull = screen.getByRole("link", { name: "A pull" }) as HTMLAnchorElement;
		expect(pull.getAttribute("href")).toBe("https://github.com/yelrom0/udl/pull/7");
	});
});
