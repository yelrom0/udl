import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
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

async function settled(): Promise<void> {
	await waitFor(() => expect(globalThis.fetch).toHaveBeenCalled());
	await act(async () => {
		await Promise.resolve();
	});
}

describe("the workspace menu", () => {
	it("shows nothing when the person may open only one workspace", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["acme"] }));
		setCurrentWorkspace("acme");
		render(<WorkspaceMenu />);
		await settled();
		expect(screen.queryByLabelText("Workspace: acme")).toBeNull();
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

	it("only remembers the workspace the page is already in, without reloading", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["acme", "other"] }));
		setCurrentWorkspace("acme");
		const assign = vi.fn();
		render(<WorkspaceMenu navigate={assign} />);
		fireEvent.click(await screen.findByLabelText("Workspace: acme"));
		fireEvent.click(await screen.findByRole("button", { name: "acme" }));
		await act(async () => {
			await Promise.resolve();
		});
		expect(assign).not.toHaveBeenCalled();
	});

	it("draws nothing when the list cannot be read", async () => {
		vi.stubGlobal("fetch", listing({}, false));
		setCurrentWorkspace("acme");
		render(<WorkspaceMenu />);
		await settled();
		expect(screen.queryByLabelText("Workspace: acme")).toBeNull();
	});

	it("draws nothing for a broken answer or a failed request", async () => {
		for (const body of [null, "text", {}, { workspaces: "acme" }]) {
			vi.stubGlobal("fetch", listing(body));
			setCurrentWorkspace("acme");
			const { unmount } = render(<WorkspaceMenu />);
			await settled();
			expect(screen.queryByLabelText("Workspace: acme")).toBeNull();
			unmount();
		}
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => {
				throw new Error("offline");
			}),
		);
		render(<WorkspaceMenu />);
		await settled();
		expect(screen.queryByLabelText("Workspace: acme")).toBeNull();
	});

	it("uses the browser's own navigation when no navigator is given", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["acme", "other"] }));
		setCurrentWorkspace("acme");
		render(<WorkspaceMenu />);
		fireEvent.click(await screen.findByLabelText("Workspace: acme"));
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
		const { unmount } = render(<WorkspaceMenu />);
		unmount();
		answer(new Response(JSON.stringify({ workspaces: ["acme", "other"] }), { status: 200 }));
		await act(async () => {
			await Promise.resolve();
		});
		expect(screen.queryByLabelText("Workspace: acme")).toBeNull();
	});

	it("says when the workspace is not available and still offers another one", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["acme", "other"] }));
		setCurrentWorkspace("gone");
		const assign = vi.fn();
		render(<WorkspaceMenu navigate={assign} />);
		expect((await screen.findByRole("alert")).textContent).toContain(
			"The workspace “gone” is not available. Choose another workspace.",
		);
		fireEvent.click(screen.getByLabelText("Workspace: gone"));
		fireEvent.click(screen.getByRole("button", { name: "acme" }));
		await waitFor(() => expect(assign).toHaveBeenCalled());
	});

	it("goes on to a renamed workspace's new address, on the same page", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["personal"], renamed: { old: "personal" } }));
		window.history.replaceState({}, "", "/ui/w/old/p/orch/board?project=x#26.1");
		const replace = vi.fn();
		render(<WorkspaceMenu replace={replace} />);
		await waitFor(() =>
			expect(replace).toHaveBeenCalledWith("/ui/w/personal/p/orch/board?project=x#26.1"),
		);
		expect(replace).toHaveBeenCalledTimes(1);
		expect(screen.queryByRole("alert")).toBeNull();
	});

	it("closes on a choice, on Escape and on a click elsewhere", async () => {
		vi.stubGlobal("fetch", listing({ workspaces: ["acme", "other"] }));
		setCurrentWorkspace("acme");
		render(<WorkspaceMenu navigate={vi.fn()} />);
		const toggle = await screen.findByLabelText("Workspace: acme");
		fireEvent.click(toggle);
		expect(screen.getByRole("button", { name: "other" })).toBeTruthy();
		fireEvent.keyDown(window, { key: "Escape" });
		expect(screen.queryByRole("button", { name: "other" })).toBeNull();
		fireEvent.click(toggle);
		fireEvent.mouseDown(document.body);
		expect(screen.queryByRole("button", { name: "other" })).toBeNull();
		fireEvent.click(toggle);
		fireEvent.click(screen.getByRole("button", { name: "other" }));
		expect(screen.queryByRole("button", { name: "other" })).toBeNull();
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
		fireEvent.click(await screen.findByLabelText("Workspace: acme"));
		fireEvent.click(await screen.findByRole("button", { name: "other" }));
		await waitFor(() => expect(assign).toHaveBeenCalledWith("/ui/w/other/"));
	});
});
