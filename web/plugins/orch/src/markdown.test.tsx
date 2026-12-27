import { render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { Markdown } from "./markdown";
import { fakeCtx } from "./testing/fake";

describe("<Markdown> references (45.22)", () => {
	const task = {
		ref: "45.19",
		kind: "task",
		key: "45.19",
		title: "Progress words",
		state: "done",
		url: "udl:task/udl/45.19",
		project: "udl",
		summary: "A summary",
	};

	function answering(): ReturnType<typeof fakeCtx> {
		return fakeCtx((name) =>
			name === "orch_references"
				? {
						project: "udl",
						refs: [
							task,
							{
								ref: "https://github.com/acme/widgets/pull/7",
								kind: "pull",
								key: "7",
								title: "Add a widget",
								state: "open",
								url: "https://github.com/acme/widgets/pull/7",
							},
						],
					}
				: {},
		);
	}

	it("links a reference only after udl answers, with the project in a udl link", async () => {
		const fake = answering();
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);

		expect(screen.queryByRole("link", { name: "45.19" })).toBeNull();
		expect(screen.getByText("See 45.19.")).toBeTruthy();
		const link = await screen.findByRole("link", { name: "45.19" });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/45.19");
		expect(link.getAttribute("target")).toBeNull();
	});

	it("opens a GitHub link in a new tab, safely", async () => {
		const fake = answering();
		render(
			<Markdown
				ctx={fake.ctx}
				project="udl"
				text={"See https://github.com/acme/widgets/pull/7."}
			/>,
		);

		const link = await screen.findByRole("link", {
			name: "https://github.com/acme/widgets/pull/7",
		});
		expect(link.getAttribute("href")).toBe("https://github.com/acme/widgets/pull/7");
		expect(link.getAttribute("target")).toBe("_blank");
		expect(link.getAttribute("rel")).toBe("noopener noreferrer");
	});

	it("asks in one call for five texts drawn together", async () => {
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
		render(
			["45.19", "45.20", "45.21", "45.22", "45.23"].map((ref) => (
				<Markdown ctx={fake.ctx} key={ref} project="udl" text={`See ${ref}.`} />
			)),
		);

		await waitFor(() => {
			expect(screen.getAllByRole("link")).toHaveLength(5);
		});
		const asked = fake.calls.filter((call) => call.name === "orch_references");
		expect(asked).toHaveLength(1);
		expect(asked[0]?.request.refs).toEqual(["45.19", "45.20", "45.21", "45.22", "45.23"]);
	});

	it("leaves the text as it is when the call fails", async () => {
		const fake = fakeCtx(() => {
			throw new Error("down");
		});
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);

		await new Promise((resolve) => setTimeout(resolve, 120));
		expect(screen.queryByRole("link")).toBeNull();
		expect(screen.getByText("See 45.19.")).toBeTruthy();
	});

	it("links whole inline code, but never a code block", async () => {
		const fake = answering();
		const { container } = render(
			<Markdown ctx={fake.ctx} project="udl" text={"`45.19` and\n\n```\n45.19\n```"} />,
		);

		const link = await screen.findByRole("link", { name: "45.19" });
		expect(link.querySelector("code")?.textContent).toBe("45.19");
		expect(container.querySelector("pre a")).toBeNull();
		expect(container.querySelector("pre")?.textContent).toContain("45.19");
	});

	it("keeps a known reference linked when the same text asks for a new one", async () => {
		const task20 = {
			...task,
			ref: "45.20",
			key: "45.20",
			title: "Other",
			url: "udl:task/udl/45.20",
		};
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs.map((ref) => (ref === "45.19" ? task : task20)),
			};
		});
		const first = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);
		await screen.findByRole("link", { name: "45.19" });
		first.unmount();
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19 and 45.20."} />);

		await screen.findByRole("link", { name: "45.20" });
		expect(screen.getByRole("link", { name: "45.19" })).toBeTruthy();
		const asked = fake.calls.filter((call) => call.name === "orch_references");
		expect(asked).toHaveLength(2);
		expect(asked[1]?.request.refs).toEqual(["45.20"]);
	});

	it("keeps a known reference linked when the next call fails", async () => {
		let calls = 0;
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			calls += 1;
			if (calls > 1) {
				throw new Error("down");
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return { project: "udl", refs: refs.map(() => task) };
		});
		const first = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);
		await screen.findByRole("link", { name: "45.19" });
		first.unmount();
		const second = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19 and 45.20."} />);

		await new Promise((resolve) => setTimeout(resolve, 120));
		expect(screen.getByRole("link", { name: "45.19" })).toBeTruthy();
		expect(screen.queryByRole("link", { name: "45.20" })).toBeNull();
		expect(second.container.textContent).toContain("45.20");
	});

	it("keeps a sanitised text sanitised while linking it", async () => {
		const fake = answering();
		const { container } = render(
			<Markdown
				ctx={fake.ctx}
				project="udl"
				text={'<script>alert(1)</script><img src="x" onerror="alert(2)"> See 45.19.'}
			/>,
		);

		await screen.findByRole("link", { name: "45.19" });
		expect(container.querySelector("script")).toBeNull();
		expect(container.querySelector("img")?.getAttribute("onerror")).toBeNull();
	});
});

describe("<Markdown> live references (45.30)", () => {
	it("asks again when its project changes and links a reference made after the text", async () => {
		let has = false;
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs
					.filter((ref) => ref === "45.40" && has)
					.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "New task",
						state: "open",
						url: `udl:task/udl/${String(ref)}`,
						project: "udl",
					})),
			};
		});
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.40."} />);
		await new Promise((resolve) => setTimeout(resolve, 120));
		expect(screen.queryByRole("link", { name: "45.40" })).toBeNull();
		has = true;
		fake.emitChange("orch_task", "project:udl");
		const link = await screen.findByRole("link", { name: "45.40" }, { timeout: 1500 });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/45.40");
	});

	it("does not ask again for another project's notice, and takes a changed title", async () => {
		let title = "Old title";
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
					title,
					state: "open",
					url: `udl:task/udl/${String(ref)}`,
					project: "udl",
				})),
			};
		});
		render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.19."} />);
		const link = await screen.findByRole("link", { name: "45.19" });
		expect(link.getAttribute("title")).toBe("Old title");
		const calls = fake.calls.filter((call) => call.name === "orch_references").length;
		fake.emitChange("orch_task", "project:other");
		await new Promise((resolve) => setTimeout(resolve, 400));
		expect(fake.calls.filter((call) => call.name === "orch_references")).toHaveLength(calls);
		title = "New title";
		fake.emitChange("orch_task", "project:udl");
		await waitFor(
			() => {
				expect(screen.getByRole("link", { name: "45.19" }).getAttribute("title")).toBe("New title");
			},
			{ timeout: 1500 },
		);
	});

	it("waits while the tab is hidden and asks once when it becomes visible", async () => {
		let has = false;
		const fake = fakeCtx((name, request) => {
			if (name !== "orch_references") {
				return {};
			}
			const refs = Array.isArray(request.refs) ? request.refs : [];
			return {
				project: "udl",
				refs: refs
					.filter((ref) => ref === "45.41" && has)
					.map((ref) => ({
						ref,
						kind: "task",
						key: String(ref),
						title: "Hidden tab task",
						state: "open",
						url: `udl:task/udl/${String(ref)}`,
						project: "udl",
					})),
			};
		});
		const original = Object.getOwnPropertyDescriptor(document, "visibilityState");
		Object.defineProperty(document, "visibilityState", {
			configurable: true,
			value: "hidden",
		});
		const removed = vi.spyOn(document, "removeEventListener");
		const view = render(<Markdown ctx={fake.ctx} project="udl" text={"See 45.41."} />);
		try {
			const calls = () => fake.calls.filter((call) => call.name === "orch_references").length;
			await new Promise((resolve) => setTimeout(resolve, 120));
			const before = calls();
			has = true;
			fake.emitChange("orch_task", "project:udl");
			fake.emitChange("orch_task", "project:udl");
			fake.emitChange("orch_task", "project:udl");
			await new Promise((resolve) => setTimeout(resolve, 400));
			expect(calls()).toBe(before);

			Object.defineProperty(document, "visibilityState", {
				configurable: true,
				value: "visible",
			});
			document.dispatchEvent(new Event("visibilitychange"));
			const link = await screen.findByRole("link", { name: "45.41" }, { timeout: 1500 });
			expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/45.41");
			expect(calls()).toBe(before + 1);

			document.dispatchEvent(new Event("visibilitychange"));
			await new Promise((resolve) => setTimeout(resolve, 400));
			expect(calls()).toBe(before + 1);

			Object.defineProperty(document, "visibilityState", {
				configurable: true,
				value: "hidden",
			});
			has = false;
			fake.emitChange("orch_task", "project:udl");
			const removesBefore = removed.mock.calls.filter(
				(call) => call[0] === "visibilitychange",
			).length;
			view.unmount();
			Object.defineProperty(document, "visibilityState", {
				configurable: true,
				value: "visible",
			});
			document.dispatchEvent(new Event("visibilitychange"));
			await new Promise((resolve) => setTimeout(resolve, 400));
			expect(calls()).toBe(before + 1);
			const removesAfter = removed.mock.calls.filter(
				(call) => call[0] === "visibilitychange",
			).length;
			expect(removesAfter).toBeGreaterThan(removesBefore);
		} finally {
			removed.mockRestore();
			if (original !== undefined) {
				Object.defineProperty(document, "visibilityState", original);
			}
		}
	});
});
