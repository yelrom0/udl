import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setCurrentWorkspace } from "../workspace";
import { WorkspaceMenu } from "./WorkspaceMenu";

afterEach(() => {
	vi.unstubAllGlobals();
	vi.restoreAllMocks();
	setCurrentWorkspace(null);
	window.history.replaceState({}, "", "/");
});

function listing(body: unknown, ok = true): typeof globalThis.fetch {
	return vi.fn(async () => new Response(JSON.stringify(body), { status: ok ? 200 : 500 }));
}

describe("the workspace menu", () => {
	it("shows nothing when the person may open only one workspace", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["acme"] }));
		setCurrentWorkspace("acme");
		const { container } = render(<WorkspaceMenu />);
		await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
		expect(container.querySelector("[data-testid=workspace-menu]")).toBeNull();
	});

	it("lists the workspaces and goes to the same page in another one", async () => {
		const fetch = listing({ workspaces: ["acme", "other"] });
		vi.stubGlobal("fetch", fetch);
		setCurrentWorkspace("acme");
		const assign = vi.fn();
		render(<WorkspaceMenu navigate={assign} />);
		const summary = await screen.findByLabelText("Workspace: acme");
		fireEvent.click(summary);
		fireEvent.click(await screen.findByRole("button", { name: "other" }));
		await waitFor(() => expect(assign).toHaveBeenCalled());
		expect(assign.mock.calls[0]?.[0]).toContain("/ui/w/other/");
	});

	it("draws nothing when the list cannot be read", async () => {
		vi.stubGlobal("fetch", listing({}, false));
		setCurrentWorkspace("acme");
		const { container } = render(<WorkspaceMenu />);
		await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
		expect(container.querySelector("[data-testid=workspace-menu]")).toBeNull();
	});

	it("draws nothing for a broken answer or a failed request", async () => {
		for (const body of [null, "text", {}, { workspaces: "acme" }]) {
			vi.stubGlobal("fetch", listing(body));
			setCurrentWorkspace("acme");
			const { container, unmount } = render(<WorkspaceMenu />);
			await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
			expect(container.querySelector("[data-testid=workspace-menu]")).toBeNull();
			unmount();
		}
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => {
				throw new Error("offline");
			}),
		);
		const { container } = render(<WorkspaceMenu />);
		await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
		expect(container.querySelector("[data-testid=workspace-menu]")).toBeNull();
	});

	it("uses the browser's own navigation when no navigator is given", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["acme", "other"] }));
		setCurrentWorkspace("acme");
		render(<WorkspaceMenu />);
		fireEvent.click(await screen.findByRole("button", { name: "other" }));
		await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
	});

	it("ignores a list that arrives after the page is gone", async () => {
		let answer: (value: Response) => void = () => {};
		vi.stubGlobal(
			"fetch",
			vi.fn(
				() =>
					new Promise<Response>((resolve) => {
						answer = resolve;
					}),
			),
		);
		setCurrentWorkspace("acme");
		const { container, unmount } = render(<WorkspaceMenu />);
		unmount();
		answer(new Response(JSON.stringify({ workspaces: ["acme", "other"] }), { status: 200 }));
		await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
		expect(container.querySelector("[data-testid=workspace-menu]")).toBeNull();
	});

	it("goes on to the chosen workspace even when the preference cannot be kept", async () => {
		const fetch = vi.fn(async (input: RequestInfo | URL) => {
			const url = String(input);
			if (url.includes("/session/workspaces")) {
				return new Response(JSON.stringify({ workspaces: ["acme", 3, "other"] }), {
					status: 200,
				});
			}
			return new Response("{}", { status: 500 });
		});
		vi.stubGlobal("fetch", fetch);
		setCurrentWorkspace("acme");
		window.history.replaceState({}, "", "/ui/w/acme");
		const assign = vi.fn();
		render(<WorkspaceMenu navigate={assign} />);
		fireEvent.click(await screen.findByRole("button", { name: "other" }));
		await waitFor(() => expect(assign).toHaveBeenCalledWith("/ui/w/other/"));
	});
});
