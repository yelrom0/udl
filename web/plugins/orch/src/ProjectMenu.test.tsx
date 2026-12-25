import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { ProjectMenu } from "./ProjectMenu";
import { chooseProject, selectedProject } from "./stores/project";
import { fakeCtx } from "./testing/fake";

const TWO = {
	projects: [
		{ name: "zebra", title: "Zebra work" },
		{ name: "alpha", title: "Alpha work" },
	],
};

beforeEach(() => {
	localStorage.clear();
	window.history.replaceState(null, "", "/ui/p/orch/board");
});

afterEach(() => {
	localStorage.clear();
	window.history.replaceState(null, "", "/ui/p/orch/board");
});

/** A menu drawn on a page with `projects` answering `orch_list_projects`. */
function drawn(projects: unknown = TWO) {
	const fake = fakeCtx((name) => {
		if (name === "orch_list_projects") {
			return projects as never;
		}
		throw new Error(`unexpected call ${name}`);
	});
	render(<ProjectMenu ctx={fake.ctx} />);
	return fake;
}

describe("the project menu (45.12)", () => {
	it("draws no menu with one project, or none", async () => {
		const one = drawn({ projects: [{ name: "only", title: "Only" }] });
		await waitFor(() => {
			expect(one.calls.some((one) => one.name === "orch_list_projects")).toBe(true);
		});
		expect(screen.queryByRole("button")).toBeNull();
	});

	it("draws a menu with two projects, showing the first by name", async () => {
		drawn();
		const button = await screen.findByRole("button", { name: "alpha" });
		expect(button.getAttribute("aria-expanded")).toBe("false");
		expect(button.getAttribute("aria-haspopup")).toBe("listbox");
	});

	it("shows the address's project first, even over the chosen one", async () => {
		window.history.replaceState(null, "", "/ui/w/acme/p/orch/board?project=zebra");
		chooseProject("alpha");
		drawn();
		const button = await screen.findByRole("button", { name: "zebra" });
		expect(button.getAttribute("title")).toBe("zebra");
	});

	it("shows the chosen project and truncates a long name", async () => {
		const long = "a-very-long-project-name-that-does-not-fit-in-the-header-button";
		chooseProject("alpha");
		drawn({ projects: [{ name: long, title: long }, ...TWO.projects] });
		const button = await screen.findByRole("button", { name: "alpha" });
		expect(button.querySelector(".truncate")).not.toBeNull();
		expect(screen.queryByRole("button", { name: long })).toBeNull();
	});

	it("opens on a click with the search field focused, and filters by name and title, any case", async () => {
		drawn();
		fireEvent.click(await screen.findByRole("button", { name: "alpha" }));
		const field = screen.getByRole("searchbox", { name: "Search projects" });
		expect(document.activeElement).toBe(field);
		expect(screen.getAllByRole("option")).toHaveLength(2);

		fireEvent.change(field, { target: { value: "ZEB" } });
		expect(screen.getAllByRole("option").map((one) => one.textContent)).toEqual([
			"Zebra workzebra",
		]);
		fireEvent.change(field, { target: { value: "alpha work" } });
		expect(screen.getAllByRole("option").map((one) => one.textContent)).toEqual([
			"Alpha workalpha",
		]);
		fireEvent.change(field, { target: { value: "nope" } });
		expect(screen.getByText("No project found")).toBeTruthy();
		expect(screen.queryAllByRole("option")).toHaveLength(0);
	});

	it("moves with the arrow keys and chooses with Enter", async () => {
		const fake = drawn();
		fireEvent.click(await screen.findByRole("button", { name: "alpha" }));
		const field = screen.getByRole("searchbox", { name: "Search projects" });
		fireEvent.keyDown(field, { key: "ArrowDown" });
		expect(screen.getAllByRole("option")[1]?.className).toContain("active");
		fireEvent.keyDown(field, { key: "ArrowUp" });
		expect(screen.getAllByRole("option")[0]?.className).toContain("active");
		fireEvent.keyDown(field, { key: "ArrowDown" });
		fireEvent.keyDown(field, { key: "Enter" });
		expect(selectedProject()).toBe("zebra");
		expect(fake.navigations).toEqual(["/p/orch/board?project=zebra"]);
		expect(screen.queryByRole("searchbox")).toBeNull();
	});

	it("closes with Escape and with a click outside, and focuses the button again", async () => {
		drawn();
		const button = await screen.findByRole("button", { name: "alpha" });
		fireEvent.click(button);
		const field = screen.getByRole("searchbox", { name: "Search projects" });
		fireEvent.keyDown(field, { key: "Escape" });
		expect(screen.queryByRole("searchbox")).toBeNull();
		expect(document.activeElement).toBe(button);

		fireEvent.click(button);
		expect(screen.getByRole("searchbox")).toBeTruthy();
		fireEvent.mouseDown(document.body);
		expect(screen.queryByRole("searchbox")).toBeNull();
	});

	it("keeps a choice made on a page that needs no project, without changing its address", async () => {
		window.history.replaceState(null, "", "/ui/account");
		const fake = drawn();
		fireEvent.click(await screen.findByRole("button", { name: "alpha" }));
		fireEvent.click(screen.getByRole("option", { name: /Zebra work/ }));
		expect(selectedProject()).toBe("zebra");
		expect(fake.navigations).toEqual([]);
		expect(window.location.pathname).toBe("/ui/account");
	});

	it("keeps a choice made on a task's page without navigating", async () => {
		window.history.replaceState(null, "", "/ui/w/acme/p/orch/tasks/26.1");
		const fake = drawn();
		fireEvent.click(await screen.findByRole("button", { name: "alpha" }));
		fireEvent.click(screen.getByRole("option", { name: /Zebra work/ }));
		expect(selectedProject()).toBe("zebra");
		expect(fake.navigations).toEqual([]);
	});

	it("opens the same page for the new project on a page that needs one, dropping the old query", async () => {
		window.history.replaceState(null, "", "/ui/w/acme/p/orch/board?state=open&text=bug");
		const fake = drawn();
		fireEvent.click(await screen.findByRole("button", { name: "alpha" }));
		fireEvent.click(screen.getByRole("option", { name: /Zebra work/ }));
		expect(fake.navigations).toEqual(["/p/orch/board?project=zebra"]);
	});

	it("scrolls a long list and finds one among 200 projects", async () => {
		const many = Array.from({ length: 200 }, (_, index) => ({
			name: `project-${String(index).padStart(3, "0")}`,
			title: `Project ${index}`,
		}));
		drawn({ projects: many });
		fireEvent.click(await screen.findByRole("button", { name: "project-000" }));
		expect(screen.getByRole("listbox").className).toContain("overflow-y-auto");
		expect(within(screen.getByRole("listbox")).getAllByRole("option")).toHaveLength(200);
		fireEvent.change(screen.getByRole("searchbox", { name: "Search projects" }), {
			target: { value: "project 199" },
		});
		expect(screen.getAllByRole("option").map((one) => one.textContent)).toEqual([
			"Project 199project-199",
		]);
	});

	it("draws nothing when the list cannot be read", async () => {
		const fake = fakeCtx(() => {
			throw new Error("no projects");
		});
		render(<ProjectMenu ctx={fake.ctx} />);
		await waitFor(() => {
			expect(fake.calls).toHaveLength(1);
		});
		expect(screen.queryByRole("button")).toBeNull();
	});
});
