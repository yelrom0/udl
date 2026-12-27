import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { JsonObject } from "@udl/ui-sdk";
import { useSyncExternalStore } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { anchorClicks } from "../../../packages/shell/src/plugins/navigation";
import { Bell } from "./bell";
import { usePageProject } from "./hooks";
import { ActionsPageView } from "./merge/page";
import { fakeCtx } from "./testing/fake";

const listeners = new Set<() => void>();
let address = "/ui/w/default/p/orch/board?project=platform";
function readAddress(): string {
	return address;
}
function subscribeAddress(listener: () => void): () => void {
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
	};
}
function go(to: string): void {
	window.setTimeout(() => {
		address = to;
		window.history.replaceState({}, "", to);
		for (const listener of [...listeners]) {
			listener();
		}
	}, 0);
}

anchorClicks({ push: go }, "/ui/w/default");

const ACTION = {
	key: "A-1",
	title: "Look at the pull",
	text: "It needs a person",
	when: "now",
	status: "open",
	task: null,
	notes: [],
	created_at: "2026-12-26T10:00:00Z",
};

function pageInbox(actions: JsonObject[]): JsonObject {
	return {
		project: "infrastructure",
		who: "me",
		auto_merge: false,
		merger: null,
		merge: {
			project: "infrastructure",
			auto_merge: false,
			merger: null,
			ready: [],
			coming: [],
			held: [],
			done: [],
		},
		questions: [],
		actions,
		agents: [],
		updated_at: "2026-12-26T10:00:00Z",
	};
}

function Page({ ctx }: { readonly ctx: ReturnType<typeof fakeCtx>["ctx"] }) {
	const current = useSyncExternalStore(subscribeAddress, readAddress, readAddress);
	const url = new URL(current, "http://localhost");
	const search = Object.fromEntries(url.searchParams);
	if (url.pathname.endsWith("/board")) {
		return <BoardPage ctx={ctx} />;
	}
	return <ActionsPageView ctx={ctx} path="actions" params={{}} search={search} />;
}

function BoardPage({ ctx }: { readonly ctx: ReturnType<typeof fakeCtx>["ctx"] }) {
	const page = usePageProject(ctx, "board", { project: "platform" }, true);
	return (
		<div>
			<p data-testid="open-project">{page.project}</p>
			<Bell ctx={ctx} />
		</div>
	);
}

afterEach(() => {
	vi.unstubAllGlobals();
	window.history.replaceState({}, "", "/");
	Reflect.deleteProperty(Element.prototype, "scrollIntoView");
});

describe("a bell line inside one workspace", () => {
	it("opens the line's project on a page that already names another", async () => {
		const scrolled: string[] = [];
		Object.defineProperty(Element.prototype, "scrollIntoView", {
			configurable: true,
			writable: true,
			value: function (this: Element) {
				scrolled.push(this.id);
			},
		});
		vi.stubGlobal(
			"fetch",
			vi.fn(
				async () =>
					new Response(JSON.stringify({ workspaces: ["default"] }), {
						status: 200,
						headers: { "Content-Type": "application/json" },
					}),
			),
		);
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				return {
					projects: [
						{ name: "platform", title: "Platform" },
						{ name: "infrastructure", title: "Infrastructure" },
					],
				};
			}
			if (name === "orch_waiting") {
				return {
					lines: [
						{
							kind: "action",
							key: "A-1",
							title: "Look at the pull",
							project: "infrastructure",
							blocking: false,
							since: null,
							task: null,
							owner_kind: null,
						},
					],
					updated_at: "2026-12-26T10:00:00Z",
				};
			}
			if (name === "orch_inbox") {
				return pageInbox(request.project === "infrastructure" ? [ACTION] : []);
			}
			return {};
		});
		render(<Page ctx={fake.ctx} />);
		await waitFor(() => {
			expect(screen.getByTestId("open-project").textContent).toBe("platform");
		});
		await waitFor(() => {
			expect(screen.getByLabelText("1 thing waits on you")).toBeTruthy();
		});
		fireEvent.click(screen.getByLabelText("1 thing waits on you"));
		const link = await screen.findByRole("link", { name: /Look at the pull/ });
		await act(async () => {
			fireEvent.click(link);
		});
		await waitFor(() => {
			expect(`${window.location.pathname}${window.location.search}${window.location.hash}`).toBe(
				"/ui/w/default/p/orch/actions?project=infrastructure#A-1",
			);
		});
		await screen.findByText("Look at the pull");
		await waitFor(() => {
			expect(scrolled).toContain("A-1");
		});
	});
});
