import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { ModelActivity, ModelsInUse } from "./modelActivity";
import { fakeCtx } from "./testing/fake";

const ROW = {
	kind: "task",
	title: "The UI plugin's skeleton",
	project: "udl",
	key: "29.2",
	agent: "alice",
	state: "working",
	start: "2026-12-26T10:00:00Z",
	end: "2026-12-26T10:05:00Z",
	turns: 3,
	tokens: 1200,
	cost: 0.12,
};

function props(ctx: ReturnType<typeof fakeCtx>["ctx"], over: Record<string, unknown> = {}) {
	return {
		ctx,
		provider: "openrouter",
		name: "deepseek/deepseek-v4.1",
		kind: "",
		project: "",
		onFilter: () => {},
		...over,
	};
}

describe("a model's activity page", () => {
	it("a model without anything says so in both parts", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: { now: [], recent: [], total: 0 },
		);
		render(<ModelActivity {...props(fake.ctx)} />);
		await waitFor(() =>
			expect(screen.getByText("Nothing is running on this model now.")).toBeTruthy(),
		);
		expect(screen.getByText("It has not worked on anything yet.")).toBeTruthy();
	});

	it("says nothing is running or worked on only after the answer", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			return new Promise<never>(() => {});
		});
		render(<ModelActivity {...props(fake.ctx)} />);
		expect(screen.queryByText("Nothing is running on this model now.")).toBeNull();
		expect(screen.queryByText("It has not worked on anything yet.")).toBeNull();
	});

	it("does not say nothing is running or worked on beside a failed read", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			throw new Error("the orchestrator is not installed");
		});
		render(<ModelActivity {...props(fake.ctx)} />);
		expect(await screen.findByText("the orchestrator is not installed")).toBeTruthy();
		expect(screen.queryByText("Nothing is running on this model now.")).toBeNull();
		expect(screen.queryByText("It has not worked on anything yet.")).toBeNull();
	});

	it("shows the rows with tokens and cost, and no comment kind in the menu", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_list_projects"
				? { projects: [{ name: "udl", title: "UDL" }] }
				: {
						now: [ROW],
						recent: [ROW, { ...ROW, kind: "chat", key: "chat-1", title: "Chat one" }],
						total: 2,
					},
		);
		render(<ModelActivity {...props(fake.ctx)} />);
		await waitFor(() => expect(screen.getAllByText("The UI plugin's skeleton").length).toBe(2));
		expect(screen.getByText("Chat one")).toBeTruthy();
		expect(screen.getAllByText("1,200 tokens").length).toBeGreaterThan(0);
		expect(screen.getAllByText("$0.12").length).toBeGreaterThan(0);
		const kind = screen.getByLabelText("Kind") as HTMLSelectElement;
		expect([...kind.options].map((one) => one.value)).toEqual(["", "task", "chat"]);
	});

	it("the second page asks for offset 50 and a filter in the address is sent", async () => {
		const calls: Record<string, unknown>[] = [];
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return { projects: [{ name: "udl", title: "UDL" }] };
			}
			calls.push(request);
			const offset = typeof request.offset === "number" ? request.offset : 0;
			return {
				now: [],
				recent: [{ ...ROW, key: `task-${offset}`, title: `Page ${offset}` }],
				total: 120,
			};
		});
		render(<ModelActivity {...props(fake.ctx, { kind: "task", project: "udl" })} />);
		await waitFor(() => expect(screen.getByText("Page 0")).toBeTruthy());
		expect(calls[0]).toMatchObject({
			provider: "openrouter",
			model: "deepseek/deepseek-v4.1",
			kind: "task",
			project: "udl",
			offset: 0,
		});
		fireEvent.click(screen.getByRole("button", { name: "Next" }));
		await waitFor(() => expect(screen.getByText("Page 50")).toBeTruthy());
		expect(calls[1]).toMatchObject({ offset: 50 });
	});
});

describe("the models in use table", () => {
	it("links each model through the address function and shows running and last used", async () => {
		const fake = fakeCtx((name) =>
			name === "orch_models_in_use"
				? {
						models: [
							{
								provider: "openrouter",
								name: "a:b@c d/e",
								running: 2,
								last_used: "2026-12-26T10:00:00Z",
							},
						],
					}
				: null,
		);
		render(
			<ModelsInUse
				ctx={fake.ctx}
				modelHref={(provider, name) => `/ui/ai/models/${provider}/${name.split("/").join("/")}`}
			/>,
		);
		const link = await screen.findByRole("link", { name: "a:b@c d/e" });
		expect(link.getAttribute("href")).toBe("/ui/ai/models/openrouter/a:b@c d/e");
		expect(screen.getByText("2")).toBeTruthy();
	});

	it("a failed read says so in its own place", async () => {
		const fake = fakeCtx((name) => {
			if (name === "orch_models_in_use") {
				throw new Error("the orchestrator is not installed");
			}
			return null;
		});
		render(<ModelsInUse ctx={fake.ctx} modelHref={() => "#"} />);
		expect(await screen.findByText("the orchestrator is not installed")).toBeTruthy();
	});
});
