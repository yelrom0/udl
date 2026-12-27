import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { addedFallback, droppedFallback, movedFallback } from "./agents/fallbacks";
import { MadeBy } from "./agents/madeBy";
import { momentOf, usageLineOf, usageToneOf, usageWordsOf } from "./agents/usage";
import type { AgentUsage } from "./model";
import { ModelLink, modelHref, modelParts } from "./modelLink";
import type { Reference } from "./references";
import { candidateRefs, linkReferences, ownHref, requestReferences } from "./references";
import { setProjectCount } from "./stores/project";
import { fakeCtx } from "./testing/fake";

function usage(over: Partial<AgentUsage>): AgentUsage {
	return {
		agent: "a",
		runner: "fake",
		model: "m",
		paid: null,
		free: null,
		state: "ok",
		problem: null,
		limited_until: null,
		requests_today: 0,
		tokens_in: 0,
		tokens_out: 0,
		cost: null,
		...over,
	};
}

describe("shared links and usage words", () => {
	it("splits model names and builds links", () => {
		expect(modelParts("openrouter/deepseek/x")).toEqual({
			provider: "openrouter",
			name: "deepseek/x",
		});
		expect(modelParts("openrouter/deepseek/x", "openrouter")).toEqual({
			provider: "openrouter",
			name: "deepseek/x",
		});
		expect(modelParts("other/x", "openrouter")).toEqual({
			provider: "openrouter",
			name: "other/x",
		});
		expect(modelParts("bare")).toEqual({ provider: "", name: "bare" });
		expect(modelHref("bare")).toContain("/ui/ai/models/-/bare");
		expect(modelHref("a/b/c")).toContain("/ui/ai/models/a/b/c");
	});

	it("draws a model link, label and nothing for an empty name", () => {
		const { rerender } = render(<ModelLink model="openrouter/deepseek/x" />);
		expect(screen.getByRole("link").getAttribute("href")).toContain("openrouter");
		rerender(<ModelLink model="deepseek/x" label="DeepSeek" />);
		expect(screen.getByRole("link").textContent).toBe("DeepSeek");
		rerender(<ModelLink model="" />);
		expect(screen.queryByRole("link")).toBeNull();
	});

	it("marks agents made by an agent with a link and others as text", () => {
		const { rerender } = render(<MadeBy value="agent:a1" />);
		expect(screen.getByRole("link", { name: "a1" }).getAttribute("href")).toContain("/agents/a1");
		rerender(<MadeBy value="owner" />);
		expect(screen.queryByRole("link")).toBeNull();
	});

	it("reads moments and usage lines in every shape", () => {
		expect(momentOf("not a date")).toBe("");
		expect(usageLineOf(usage({ problem: "down" }))).toBe("down");
		expect(usageLineOf(usage({ limited_until: "2026-12-27T10:00:00Z" }))).toContain(
			"limited until",
		);
		expect(usageLineOf(usage({ limited_until: "nope" }))).toBe("");
		expect(
			usageLineOf(
				usage({
					paid: { left: 2, limit: 10, spent: null, spent_today: null, free_tier: null },
				}),
			),
		).toContain("of $10");
		expect(
			usageLineOf(
				usage({
					paid: { left: 2, limit: null, spent: null, spent_today: null, free_tier: null },
				}),
			),
		).toBe("$2 left");
		expect(
			usageLineOf(
				usage({
					free: { left: 1, allowance: 10, requests_today: 0, resets_at: "nope" },
				}),
			),
		).toBe("1 of 10 requests left");
		expect(usageLineOf(usage({}))).toBe("");
	});

	it("picks the usage tone and words", () => {
		expect(usageToneOf(usage({ state: "out" }))).toBe("text-error");
		expect(usageToneOf(usage({ state: "low" }))).toBe("text-warning");
		expect(usageToneOf(usage({ state: "unknown" }))).toBe("text-warning");
		expect(usageToneOf(usage({ problem: "bad" }))).toBe("text-warning");
		expect(usageToneOf(usage({}))).toBe("text-base-content/60");
		expect(
			usageWordsOf(
				usage({
					paid: { spent: null, limit: 10, left: null, spent_today: null, free_tier: null },
					requests_today: 1,
					tokens_in: 2,
					tokens_out: 3,
					cost: 1,
				}),
			),
		).toEqual(["Of $10", "1 request, 2 in, 3 out, $1"]);
		expect(
			usageWordsOf(
				usage({
					paid: { spent: 1, limit: null, left: null, spent_today: 2, free_tier: null },
				}),
			),
		).toEqual(["Spent $1", "$2 today", "0 requests"]);
	});

	it("adds, moves and drops fallbacks at the edges", () => {
		expect(addedFallback(["a"], "", "p")).toEqual(["a"]);
		expect(addedFallback(["a"], "p", "p")).toEqual(["a"]);
		expect(addedFallback(["a"], "a", "p")).toEqual(["a"]);
		expect(addedFallback(["a"], "b", "p")).toEqual(["a", "b"]);
		expect(movedFallback(["a", "b"], -1, 1)).toEqual(["a", "b"]);
		expect(movedFallback(["a", "b"], 2, 1)).toEqual(["a", "b"]);
		expect(movedFallback(["a", "b"], 0, 1)).toEqual(["b", "a"]);
		expect(droppedFallback(["a", "b"], "x", "b")).toEqual(["a", "b"]);
		expect(droppedFallback(["a", "b"], "a", "a")).toEqual(["a", "b"]);
		expect(droppedFallback(["a", "b"], "a", "b")).toEqual(["b", "a"]);
	});

	it("links references in every shape and collects candidates", () => {
		const one: Reference = {
			ref: "45.1",
			kind: "task",
			key: "45.1",
			title: "",
			state: "open",
			url: "https://github.com/acme/w/pull/1",
			project: "p",
			summary: null,
			assignee: null,
			size: null,
			updatedAt: null,
			checks: null,
			review: null,
		};
		const map = new Map<string, Reference>([
			["45.1", one],
			["45.2", { ...one, ref: "45.2", url: "not-a-link" }],
		]);
		const root = document.createElement("div");
		root.innerHTML =
			'<p>45.1 and 45.2 and 45.3</p><a data-ref="45.1" title="old">x</a><pre><code>45.1</code></pre><code>45.1</code><code>not</code><a data-reference="45.2">y</a><a data-reference="">z</a>';
		linkReferences(root, map, "p");
		expect(root.querySelector('a[target="_blank"]')?.getAttribute("href")).toBe(
			"https://github.com/acme/w/pull/1",
		);
		expect(root.querySelector("a[data-ref]")?.getAttribute("title")).toBeNull();
		expect(candidateRefs(root)).toContain("45.1");
		expect(candidateRefs(root)).toContain("45.2");
	});

	it("skips unknown, invalid and titled references in text, anchors and code", () => {
		const base: Reference = {
			ref: "45.1",
			kind: "task",
			key: "45.1",
			title: "Title",
			state: "open",
			url: "udl:task/p/45.1",
			project: "p",
			summary: null,
			assignee: null,
			size: null,
			updatedAt: null,
			checks: null,
			review: null,
		};
		const map = new Map<string, Reference>([
			["45.1", base],
			["45.2", { ...base, ref: "45.2", url: "bad", title: "" }],
			["45.3", { ...base, ref: "45.3", title: "" }],
		]);
		const root = document.createElement("div");
		root.innerHTML =
			'<p>45.1 45.2 45.9 plain</p><p>45.1</p><a data-ref="45.1">a</a><a data-ref="45.9">b</a><code> </code><code>45.2</code><code>45.9</code><pre><code>45.1</code></pre><a data-reference="45.3" data-ref="45.3">c</a><a data-reference="">d</a>';
		linkReferences(root, map, "p");
		expect(root.querySelector('a[data-ref="45.1"]')?.getAttribute("title")).toBe("Title");
		expect(candidateRefs(root)).toContain("45.3");
	});

	it("asks for references, ignores empty names and survives a throwing listener", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx((name, request) => {
				if (name !== "orch_references") return {};
				const refs = Array.isArray(request.refs) ? request.refs : [];
				return {
					project: "p",
					refs: refs.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "T",
						state: "open",
						url: `udl:task/p/${String(ref)}`,
						project: "p",
					})),
					later: [],
				};
			});
			const empty = await requestReferences(fake.ctx, "p", "", ["", ""]);
			expect(empty.size).toBe(0);
			const asked = requestReferences(
				fake.ctx,
				"p",
				"r",
				["45.1", "https://github.com/a/b/pull/1"],
				() => {
					throw new Error("gone");
				},
			);
			await vi.advanceTimersByTimeAsync(100);
			expect((await asked).size).toBe(2);
			fake.emitChange("*", "*");
			const wildcard = requestReferences(fake.ctx, "p", "r", ["45.1"]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await wildcard).size).toBe(1);
			fake.emitChange("orch_task", "project:other");
			fake.emitChange("orch_task", ":");
			fake.emitChange("orch_task", "weird");
		} finally {
			vi.useRealTimers();
		}
	});

	it("builds own links for every kind and refuses bad ones", () => {
		expect(ownHref("https://example.com", "p")).toBeNull();
		expect(ownHref("udl:unknown/x/y", "p")).toBeNull();
		expect(ownHref("udl:agent/", "p")).toBeNull();
		expect(ownHref("udl:agent/a1", "p")).toContain("/agents/a1");
		setProjectCount(2);
		expect(ownHref("udl:task/p/45.1", "p")).toContain("project=p");
		setProjectCount(0);
		expect(ownHref("udl:action/p/A-1", "p")).toContain("#A-1");
		expect(ownHref("udl:task/p", "p")).toBeNull();
	});
});
