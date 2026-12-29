import { describe, expect, it, vi } from "vitest";
import type { Reference } from "./references";
import {
	candidateRefs,
	findReferences,
	laterOf,
	linkReferences,
	onReferencesChanged,
	ownHref,
	referencesOf,
	requestReferences,
	wholeCandidate,
} from "./references";
import { setProjectCount } from "./stores/project";
import { fakeCtx } from "./testing/fake";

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
		expect(wholeCandidate("   ")).toBeNull();
		expect(findReferences("feature 45.19").some((one) => one.ref === "45.19")).toBe(true);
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

	it("skips an answer row with no ref", () => {
		expect(
			referencesOf({ project: "udl", refs: [{ ref: "" }, { ref: "45.1", kind: "task" }] }),
		).toHaveLength(1);
	});

	it("reads which refs were left for later", () => {
		expect([...laterOf({ refs: [], later: ["https://github.com/a/b/pull/1", ""] })]).toEqual([
			"https://github.com/a/b/pull/1",
		]);
	});

	it("asks udl and GitHub in separate calls, in pieces of 200", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx((name, request) => {
				if (name !== "orch_references") {
					return {};
				}
				const refs = Array.isArray(request.refs) ? request.refs : [];
				return {
					project: "udl",
					refs: refs.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "",
						state: "open",
						url: `udl:task/udl/${String(ref)}`,
						project: "udl",
					})),
				};
			});
			const udlRefs = Array.from({ length: 201 }, (_, index) => `45.${String(index + 1)}`);
			const githubRef = "https://github.com/acme/widgets/pull/7";
			const pending = requestReferences(fake.ctx, "udl", "", [...udlRefs, githubRef]);
			await vi.advanceTimersByTimeAsync(100);
			const found = await pending;
			expect(found.size).toBe(202);
			const asked = fake.calls.filter((call) => call.name === "orch_references");
			expect(asked).toHaveLength(3);
			expect(asked.map((call) => (call.request.refs as string[]).length).sort()).toEqual([
				1, 1, 200,
			]);
			const github = asked.find(
				(call) => (call.request.refs as string[]).includes(githubRef) === true,
			);
			expect(github?.request.refs).toEqual([githubRef]);
			const askedUdl = asked
				.filter((call) => call !== github)
				.flatMap((call) => call.request.refs as string[])
				.sort();
			expect(askedUdl).toEqual([...udlRefs].sort());
		} finally {
			vi.useRealTimers();
		}
	});

	it("hands udl's links on before GitHub answers", async () => {
		vi.useFakeTimers();
		try {
			const udlRef = "45.19";
			const githubRef = "https://github.com/acme/widgets/pull/7";
			const fake = fakeCtx((name, request) => {
				if (name !== "orch_references") {
					return {};
				}
				const refs = Array.isArray(request.refs) ? request.refs : [];
				if (refs.includes(githubRef)) {
					return new Promise<never>(() => {});
				}
				return {
					project: "udl",
					refs: refs.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "",
						state: "open",
						url: `udl:task/udl/${String(ref)}`,
						project: "udl",
					})),
				};
			});
			const answers: ReadonlyMap<string, Reference>[] = [];
			void requestReferences(fake.ctx, "udl", "", [udlRef, githubRef], (found) => {
				answers.push(found);
			});
			await vi.advanceTimersByTimeAsync(100);
			expect(answers).toHaveLength(1);
			expect([...(answers[0]?.keys() ?? [])]).toEqual([udlRef]);
		} finally {
			vi.useRealTimers();
		}
	});

	it("asks a later ref again twice with growing pauses, then stops", async () => {
		vi.useFakeTimers();
		try {
			const url = "https://github.com/acme/widgets/pull/7";
			let calls = 0;
			const fake = fakeCtx((name, request) => {
				if (name !== "orch_references") {
					return {};
				}
				calls += 1;
				const refs = Array.isArray(request.refs) ? request.refs : [];
				return { project: "udl", refs: [], later: refs };
			});
			const first = requestReferences(fake.ctx, "udl", "", [url]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await first).size).toBe(0);
			expect(calls).toBe(1);
			await vi.advanceTimersByTimeAsync(400);
			expect(calls).toBe(1);
			await vi.advanceTimersByTimeAsync(200);
			expect(calls).toBe(2);
			await vi.advanceTimersByTimeAsync(1_500);
			await vi.advanceTimersByTimeAsync(100);
			expect(calls).toBe(3);
			await vi.advanceTimersByTimeAsync(60_000);
			expect(calls).toBe(3);
		} finally {
			vi.useRealTimers();
		}
	});

	it("asks all later refs again in one call and brings them into links", async () => {
		vi.useFakeTimers();
		try {
			const one = "https://github.com/acme/widgets/pull/7";
			const two = "https://github.com/acme/widgets/pull/8";
			let calls = 0;
			const asked: string[][] = [];
			const fake = fakeCtx((name, request) => {
				if (name !== "orch_references") {
					return {};
				}
				calls += 1;
				const refs = Array.isArray(request.refs) ? request.refs : [];
				asked.push(refs.filter((ref): ref is string => typeof ref === "string"));
				if (calls === 1) {
					return { project: "udl", refs: [], later: [one, two] };
				}
				return {
					project: "udl",
					refs: refs.map((ref) => ({
						ref,
						kind: "pull",
						key: ref === one ? "7" : "8",
						title: "Pull",
						state: "open",
						url: ref,
						project: "udl",
					})),
				};
			});
			const answers: ReadonlyMap<string, Reference>[] = [];
			const first = requestReferences(fake.ctx, "udl", "", [one, two], (found) => {
				answers.push(found);
			});
			await vi.advanceTimersByTimeAsync(100);
			expect((await first).size).toBe(0);
			await vi.advanceTimersByTimeAsync(500);
			await vi.advanceTimersByTimeAsync(100);
			expect(calls).toBe(2);
			expect(asked[1]).toEqual([one, two]);
			expect([...(answers.at(-1)?.keys() ?? [])].sort()).toEqual([one, two]);
		} finally {
			vi.useRealTimers();
		}
	});

	it("turns inline code that becomes a link into only a link", () => {
		const root = document.createElement("div");
		root.innerHTML =
			'<code class="udl-inline-code udl-inline-copy" role="button" tabindex="0">45.19</code>';
		const map = new Map([
			[
				"45.19",
				{
					ref: "45.19",
					kind: "task",
					key: "45.19",
					title: "",
					state: "open",
					url: "udl:task/udl/45.19",
					project: "udl",
					summary: null,
					assignee: null,
					size: null,
					updatedAt: null,
					checks: null,
					review: null,
				},
			],
		]);
		linkReferences(root, map, "udl");
		const code = root.querySelector("a code");
		expect(code).not.toBeNull();
		expect(code?.className).not.toContain("udl-inline-copy");
		expect(code?.getAttribute("role")).toBeNull();
		expect(code?.getAttribute("tabindex")).toBeNull();
	});

	it("builds a udl link with its project in the address, as KeyLink", () => {
		setProjectCount(2);
		try {
			expect(ownHref("udl:task/udl/45.19", "")).toBe("/ui/p/orch/tasks/45.19?project=udl");
			expect(ownHref("udl:action/udl/A-3", "")).toBe("/ui/p/orch/actions?project=udl#A-3");
			expect(ownHref("udl:agent/deepseek-a", "")).toBe("/ui/p/orch/agents/deepseek-a");
			expect(ownHref("https://github.com/a/b/pull/1", "")).toBeNull();
			expect(ownHref("udl:unknown/x/1", "")).toBeNull();
			expect(ownHref("udl:agent/", "")).toBeNull();
			expect(ownHref("udl:task/udl", "")).toBeNull();
			expect(ownHref("udl:task//45.19", "")).toBeNull();
			expect(ownHref("udl:", "")).toBeNull();
		} finally {
			setProjectCount(0);
		}
	});

	it("combines two notices, follows a wildcard, and ignores a notice with no project", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx(() => ({}));
			let called = 0;
			const stop = onReferencesChanged(fake.ctx, "udl", () => {
				called += 1;
			});
			fake.emitChange("orch_task", "project:");
			fake.emitChange("orch_task", "project:udl");
			fake.emitChange("orch_task", "project:udl");
			await vi.advanceTimersByTimeAsync(300);
			expect(called).toBe(1);
			fake.emitChange("*", "*", "*");
			await vi.advanceTimersByTimeAsync(300);
			expect(called).toBe(2);
			stop();
		} finally {
			vi.useRealTimers();
		}
	});

	it("keeps two hidden projects separate and ignores visibility changes while still hidden", async () => {
		vi.useFakeTimers();
		const original = document.visibilityState;
		try {
			const fake = fakeCtx(() => ({}));
			let first = 0;
			let second = 0;
			const stopFirst = onReferencesChanged(fake.ctx, "udl", () => {
				first += 1;
			});
			const stopSecond = onReferencesChanged(fake.ctx, "other", () => {
				second += 1;
			});
			Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
			fake.emitChange("orch_task", "project:udl");
			fake.emitChange("orch_task", "project:other");
			await vi.advanceTimersByTimeAsync(300);
			document.dispatchEvent(new Event("visibilitychange"));
			await vi.advanceTimersByTimeAsync(300);
			expect(first + second).toBe(0);
			stopFirst();
			Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
			document.dispatchEvent(new Event("visibilitychange"));
			await vi.advanceTimersByTimeAsync(300);
			expect(first).toBe(0);
			expect(second).toBe(1);
			stopSecond();
		} finally {
			Object.defineProperty(document, "visibilityState", {
				value: original,
				configurable: true,
			});
			vi.useRealTimers();
		}
	});

	it("sends a repository with a GitHub request and catches an answer callback that fails", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx((name) => {
				if (name !== "orch_references") {
					return {};
				}
				return {
					refs: [
						{
							ref: "#1",
							kind: "pull",
							key: "1",
							title: "One",
							url: "https://github.com/a/b/pull/1",
							project: "",
						},
					],
				};
			});
			const pending = requestReferences(fake.ctx, "udl", "a/b", ["#1"], () => {
				throw new Error("page gone");
			});
			await vi.advanceTimersByTimeAsync(50);
			const found = await pending;
			expect(found.get("#1")?.title).toBe("One");
			expect(fake.calls[0]?.request).toMatchObject({ repo: "a/b" });
		} finally {
			vi.useRealTimers();
		}
	});

	it("clears a project's udl entries on a change notice, and asks only what is asked again", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx((name, request) => {
				if (name !== "orch_references") {
					return {};
				}
				const refs = Array.isArray(request.refs) ? request.refs : [];
				return {
					project: "udl",
					refs: refs.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "Task",
						state: "open",
						url: `udl:task/udl/${String(ref)}`,
						project: "udl",
					})),
				};
			});
			const first = requestReferences(fake.ctx, "udl", "", ["45.19"]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await first).size).toBe(1);
			const before = fake.calls.length;
			fake.emitChange("orch_task", "project:other");
			const same = requestReferences(fake.ctx, "udl", "", ["45.19"]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await same).size).toBe(1);
			expect(fake.calls.length).toBe(before);
			fake.emitChange("orch_task", "project:udl");
			const again = requestReferences(fake.ctx, "udl", "", ["45.19"]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await again).size).toBe(1);
			expect(fake.calls.length).toBe(before + 1);
		} finally {
			vi.useRealTimers();
		}
	});

	it("lets a GitHub entry and a missing ref expire after five minutes", async () => {
		vi.useFakeTimers();
		try {
			const url = "https://github.com/acme/widgets/pull/7";
			let calls = 0;
			const fake = fakeCtx((name, request) => {
				if (name !== "orch_references") {
					return {};
				}
				calls += 1;
				const refs = Array.isArray(request.refs) ? request.refs : [];
				return {
					project: "udl",
					refs: refs.map((ref) => ({
						ref,
						kind: "pull",
						key: "7",
						title: "Pull",
						state: "open",
						url,
						project: "udl",
					})),
				};
			});
			const first = requestReferences(fake.ctx, "udl", "", [url]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await first).size).toBe(1);
			fake.emitChange("orch_task", "project:udl");
			const cached = requestReferences(fake.ctx, "udl", "", [url]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await cached).size).toBe(1);
			expect(calls).toBe(1);
			vi.advanceTimersByTime(5 * 60_000);
			const expired = requestReferences(fake.ctx, "udl", "", [url]);
			await vi.advanceTimersByTimeAsync(100);
			expect((await expired).size).toBe(1);
			expect(calls).toBe(2);
		} finally {
			vi.useRealTimers();
		}
	});

	it("takes over a changed title on an existing link and removes an empty one", () => {
		const root = document.createElement("div");
		root.innerHTML = '<a data-ref="45.19" title="Old" href="/x">45.19</a>';
		const make = (title: string) => ({
			ref: "45.19",
			kind: "task",
			key: "45.19",
			title,
			state: "open",
			url: "udl:task/udl/45.19",
			project: "udl",
			summary: null,
			assignee: null,
			size: null,
			updatedAt: null,
			checks: null,
			review: null,
		});
		linkReferences(root, new Map([["45.19", make("New")]]), "udl");
		expect(root.querySelector("a")?.getAttribute("title")).toBe("New");
		linkReferences(root, new Map([["45.19", make("")]]), "udl");
		expect(root.querySelector("a")?.hasAttribute("title")).toBe(false);
	});

	it("leaves text inside a link, a code block or a heading alone", () => {
		const root = document.createElement("div");
		root.innerHTML = "<a href='/x'>45.19</a><pre>45.19</pre><h1>45.19</h1><p>45.19</p>";
		const reference = {
			ref: "45.19",
			kind: "task",
			key: "45.19",
			title: "",
			state: "open",
			url: "udl:task/udl/45.19",
			project: "udl",
			summary: null,
			assignee: null,
			size: null,
			updatedAt: null,
			checks: null,
			review: null,
		};
		linkReferences(root, new Map([["45.19", reference]]), "udl");
		expect(root.querySelectorAll("a")).toHaveLength(2);
		expect(root.querySelector("p a")?.textContent).toBe("45.19");
	});

	it("asks a page again after a change, catches a listener's failure, and forgets a stopped one", async () => {
		vi.useFakeTimers();
		try {
			const fake = fakeCtx(() => ({}));
			let called = 0;
			let second = 0;
			const stopFirst = onReferencesChanged(fake.ctx, "udl", () => {
				called += 1;
				throw new Error("page gone");
			});
			const stopSecond = onReferencesChanged(fake.ctx, "udl", () => {
				second += 1;
			});
			fake.emitChange("orch_task", "project:udl");
			await vi.advanceTimersByTimeAsync(300);
			expect(called).toBe(1);
			expect(second).toBe(1);
			stopFirst();
			stopSecond();
			fake.emitChange("orch_task", "project:udl");
			await vi.advanceTimersByTimeAsync(300);
			expect(called).toBe(1);
		} finally {
			vi.useRealTimers();
		}
	});

	it("drops a listener that stops while its change waits, and waits while the tab is hidden", async () => {
		vi.useFakeTimers();
		const original = document.visibilityState;
		try {
			const fake = fakeCtx(() => ({}));
			let called = 0;
			const stop = onReferencesChanged(fake.ctx, "udl", () => {
				called += 1;
			});
			fake.emitChange("orch_task", "project:udl");
			stop();
			await vi.advanceTimersByTimeAsync(300);
			expect(called).toBe(0);
			Object.defineProperty(document, "visibilityState", { value: "hidden", configurable: true });
			const stopHidden = onReferencesChanged(fake.ctx, "udl", () => {
				called += 1;
			});
			fake.emitChange("orch_task", "project:udl");
			await vi.advanceTimersByTimeAsync(500);
			expect(called).toBe(0);
			Object.defineProperty(document, "visibilityState", { value: "visible", configurable: true });
			document.dispatchEvent(new Event("visibilitychange"));
			await vi.advanceTimersByTimeAsync(300);
			expect(called).toBe(1);
			stopHidden();
		} finally {
			Object.defineProperty(document, "visibilityState", {
				value: original,
				configurable: true,
			});
			vi.useRealTimers();
		}
	});

	it("skips an existing link it does not know and a reference that has no link to go to", () => {
		const root = document.createElement("div");
		root.innerHTML =
			'<a data-ref="99.1" href="/x">99.1</a><p>45.19</p><code></code><code>hello</code><code>45.99</code><code>45.18</code>';
		const base = {
			ref: "45.19",
			kind: "task",
			key: "45.19",
			title: "",
			state: "open",
			url: "udl:task/udl/45.19",
			project: "udl",
			summary: null,
			assignee: null,
			size: null,
			updatedAt: null,
			checks: null,
			review: null,
		};
		const map = new Map([
			["45.19", { ...base, url: "https://example.com/45.19" }],
			["45.18", { ...base, ref: "45.18", key: "45.18", project: "", url: "udl:task/udl/45.18" }],
		]);
		linkReferences(root, map, "udl");
		expect(root.querySelector("p")?.textContent).toBe("45.19");
		expect(root.querySelector("p a")).toBeNull();
		expect(root.querySelectorAll("code")).toHaveLength(4);
		expect(root.querySelector("a[data-ref='99.1']")?.getAttribute("href")).toBe("/x");
	});

	it("reads refs from anchors with and without a stored ref, and skips empty ones", () => {
		const root = document.createElement("div");
		root.innerHTML =
			'<a data-reference="task" data-ref="45.19">ignored</a><a data-reference="task">45.20</a><a data-reference="task">hello</a><a data-reference="task" data-ref="">45.21</a>';
		expect(candidateRefs(root)).toEqual(["45.19", "45.20"]);
	});

	it("turns only udl links and https://github.com/ into links", () => {
		const root = document.createElement("div");
		root.innerHTML =
			"<p>javascript:alert(1) data:text/html,x http://example.com/a https://github.com/a/b/pull/1</p>";
		const make = (ref: string, url: string) => ({
			ref,
			kind: "pull",
			key: "1",
			title: "",
			state: "open",
			url,
			project: "udl",
			summary: null,
			assignee: null,
			size: null,
			updatedAt: null,
			checks: null,
			review: null,
		});
		const map = new Map([
			["javascript:alert(1)", make("javascript:alert(1)", "javascript:alert(1)")],
			["data:text/html,x", make("data:text/html,x", "data:text/html,x")],
			["http://example.com/a", make("http://example.com/a", "http://example.com/a")],
			[
				"https://github.com/a/b/pull/1",
				make("https://github.com/a/b/pull/1", "https://github.com/a/b/pull/1"),
			],
		]);
		linkReferences(root, map, "udl");
		expect(Array.from(root.querySelectorAll("a")).map((a) => a.getAttribute("href"))).toEqual([
			"https://github.com/a/b/pull/1",
		]);
		expect(root.textContent).toContain("javascript:alert(1)");
	});
});
