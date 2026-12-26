import { describe, expect, it } from "vitest";
import { findReferences, ownHref, referencesOf, wholeCandidate } from "./references";
import { setProjectCount } from "./stores/project";

function refsOf(text: string): readonly string[] {
	return findReferences(text).map((one) => one.ref);
}

describe("references in a text (45.22)", () => {
	it("finds keys, numbers, commits, branches and files in order", () => {
		expect(refsOf("See 45.19, Q-2, A-3, #254, 0edfd354, feat/x and src/a.py:40-52.")).toEqual([
			"45.19",
			"Q-2",
			"A-3",
			"#254",
			"0edfd354",
			"feat/x",
			"src/a.py:40-52",
		]);
	});

	it("finds a feature key only after the word feature or as inline code", () => {
		expect(refsOf("feature 45")).toEqual(["45"]);
		expect(refsOf("Feature 45")).toEqual(["45"]);
		expect(refsOf("45")).toEqual([]);
		expect(wholeCandidate("45")).toBe("45");
		expect(wholeCandidate(" 45 ")).toBe("45");
		expect(wholeCandidate("45.19")).toBe("45.19");
		expect(wholeCandidate("$2.63")).toBeNull();
		expect(wholeCandidate("3.14.9")).toBeNull();
	});

	it("finds GitHub and udl addresses whole, without trailing punctuation", () => {
		expect(refsOf("(https://github.com/acme/widgets/pull/7).")).toEqual([
			"https://github.com/acme/widgets/pull/7",
		]);
		expect(refsOf("udl:task/udl/45.22, and more")).toEqual(["udl:task/udl/45.22"]);
	});

	it("does not mistake versions, dates, amounts, times or bare words for references", () => {
		for (const text of [
			"3.14.9",
			"version 3.14.9",
			"2026-12-26",
			"26 Dec 2026",
			"$2.63",
			"$12.50",
			"12:30",
			"deadbeef",
			"1234567",
			"v1.2.3",
			"1.2",
			"45.0",
			"not a reference",
			"http://example.com/a/b",
		]) {
			expect(refsOf(text), text).toEqual([]);
		}
	});

	it("does not take a commit from inside a branch or a path", () => {
		expect(refsOf("feat/0edfd354 and src/abc1234/x.py")).toEqual([
			"feat/0edfd354",
			"src/abc1234/x.py",
		]);
	});

	it("reads the answer's references", () => {
		expect(
			referencesOf({
				project: "udl",
				refs: [
					{
						ref: "45.19",
						kind: "task",
						key: "45.19",
						title: "Header",
						state: "done",
						url: "udl:task/udl/45.19",
						project: "udl",
						summary: "A summary",
						checks: "pass",
						review: "approve",
						updated_at: "2026-12-26T00:00:00Z",
					},
				],
			}),
		).toEqual([
			{
				ref: "45.19",
				kind: "task",
				key: "45.19",
				title: "Header",
				state: "done",
				url: "udl:task/udl/45.19",
				project: "udl",
				summary: "A summary",
				assignee: null,
				size: null,
				updatedAt: "2026-12-26T00:00:00Z",
				checks: "pass",
				review: "approve",
			},
		]);
	});

	it("builds a udl link with its project in the address, as KeyLink", () => {
		setProjectCount(2);
		try {
			expect(ownHref("udl:task/udl/45.19", "")).toBe("/ui/p/orch/tasks/45.19?project=udl");
			expect(ownHref("udl:action/udl/A-3", "")).toBe("/ui/p/orch/actions?project=udl#A-3");
			expect(ownHref("udl:agent/deepseek-a", "")).toBe("/ui/p/orch/agents/deepseek-a");
			expect(ownHref("https://github.com/a/b/pull/1", "")).toBeNull();
		} finally {
			setProjectCount(0);
		}
	});
});
