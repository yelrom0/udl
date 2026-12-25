import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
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
		const field = screen.getByRole("combobox", { name: "Search projects" });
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
		const field = screen.getByRole("combobox", { name: "Search projects" });
		expect(field.getAttribute("aria-expanded")).toBe("true");
		expect(field.getAttribute("aria-controls")).toBe(screen.getByRole("listbox").id);
		expect(field.getAttribute("aria-activedescendant")).toBe(screen.getAllByRole("option")[0]?.id);
		fireEvent.keyDown(field, { key: "ArrowDown" });
		expect(screen.getAllByRole("option")[1]?.className).toContain("active");
		expect(field.getAttribute("aria-activedescendant")).toBe(screen.getAllByRole("option")[1]?.id);
		fireEvent.keyDown(field, { key: "ArrowUp" });
		expect(screen.getAllByRole("option")[0]?.className).toContain("active");
		fireEvent.keyDown(field, { key: "ArrowDown" });
		fireEvent.keyDown(field, { key: "Enter" });
		expect(selectedProject()).toBe("zebra");
		expect(fake.navigations).toEqual(["/p/orch/board?project=zebra"]);
		expect(screen.queryByRole("combobox")).toBeNull();
	});

	it("closes with Escape and with a click outside, and focuses the button again", async () => {
		drawn();
		const button = await screen.findByRole("button", { name: "alpha" });
		fireEvent.click(button);
		const field = screen.getByRole("combobox", { name: "Search projects" });
		fireEvent.keyDown(field, { key: "Escape" });
		expect(screen.queryByRole("combobox")).toBeNull();
		expect(document.activeElement).toBe(button);

		fireEvent.click(button);
		expect(screen.getByRole("combobox")).toBeTruthy();
		fireEvent.mouseDown(document.body);
		expect(screen.queryByRole("combobox")).toBeNull();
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

	it.each([
		[
			"search",
			"/ui/w/acme/p/orch/search?q=bug&project=alpha",
			"/p/orch/search?q=bug&project=zebra",
		],
		[
			"board",
			"/ui/w/acme/p/orch/board?state=open&text=crash&project=alpha",
			"/p/orch/board?state=open&text=crash&project=zebra",
		],
		[
			"progress",
			"/ui/w/acme/p/orch/progress?range=2w&series=merged,forecast&project=alpha",
			"/p/orch/progress?range=2w&series=merged%2Cforecast&project=zebra",
		],
	])("keeps the %s page's own filters when choosing another project", async (_name, at, to) => {
		window.history.replaceState(null, "", at);
		const fake = drawn();
		fireEvent.click(await screen.findByRole("button", { name: "alpha" }));
		fireEvent.click(screen.getByRole("option", { name: /Zebra work/ }));
		expect(fake.navigations).toEqual([to]);
	});

	it("drops filters that belong to one project when choosing another", async () => {
		window.history.replaceState(
			null,
			"",
			"/ui/w/acme/p/orch/progress?feature=F-1&day=2026-11-13&session=s-1&since=2026-11-13&project=alpha",
		);
		const fake = drawn();
		fireEvent.click(await screen.findByRole("button", { name: "alpha" }));
		fireEvent.click(screen.getByRole("option", { name: /Zebra work/ }));
		expect(fake.navigations).toEqual(["/p/orch/progress?project=zebra"]);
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
		fireEvent.change(screen.getByRole("combobox", { name: "Search projects" }), {
			target: { value: "project 199" },
		});
		expect(screen.getAllByRole("option").map((one) => one.textContent)).toEqual([
			"Project 199project-199",
		]);
	});

	it("scrolls the marked row into view as the arrow keys move it", async () => {
		const many = Array.from({ length: 200 }, (_, index) => ({
			name: `project-${String(index).padStart(3, "0")}`,
			title: `Project ${index}`,
		}));
		const scroll = vi.fn();
		const original = HTMLElement.prototype.scrollIntoView;
		HTMLElement.prototype.scrollIntoView = scroll;
		try {
			drawn({ projects: many });
			fireEvent.click(await screen.findByRole("button", { name: "project-000" }));
			const field = screen.getByRole("combobox", { name: "Search projects" });
			scroll.mockClear();
			fireEvent.keyDown(field, { key: "ArrowDown" });
			await waitFor(() => {
				expect(scroll).toHaveBeenCalled();
			});
			expect(scroll.mock.contexts.at(-1)).toBe(screen.getAllByRole("option")[1]);
		} finally {
			HTMLElement.prototype.scrollIntoView = original;
		}
	});

	it("reads the list again each time it opens, keeping the old one until the answer", async () => {
		let answer: (value: unknown) => void = () => {};
		let calls = 0;
		const fake = fakeCtx((name) => {
			if (name !== "orch_list_projects") {
				throw new Error(`unexpected call ${name}`);
			}
			calls += 1;
			if (calls === 1) {
				return TWO as never;
			}
			return new Promise<never>((resolve) => {
				answer = resolve as (value: unknown) => void;
			});
		});
		render(<ProjectMenu ctx={fake.ctx} />);
		const button = await screen.findByRole("button", { name: "alpha" });
		fireEvent.click(button);
		expect(calls).toBe(2);
		expect(screen.getAllByRole("option")).toHaveLength(2);
		answer({
			projects: [
				{ name: "alpha", title: "Alpha work" },
				{ name: "beta", title: "Beta work" },
				{ name: "zebra", title: "Zebra work" },
			],
		});
		await waitFor(() => {
			expect(screen.getAllByRole("option")).toHaveLength(3);
		});
	});

	it("shows the chosen project on a page that needs none, even when its address names another", async () => {
		window.history.replaceState(null, "", "/ui/w/acme/p/orch/tasks/1.1?project=alpha");
		chooseProject("alpha");
		drawn();
		const button = await screen.findByRole("button", { name: "alpha" });
		fireEvent.click(button);
		fireEvent.click(screen.getByRole("option", { name: /Zebra work/ }));
		expect(selectedProject()).toBe("zebra");
		expect(await screen.findByRole("button", { name: "zebra" })).toBeTruthy();
		expect(window.location.search).toBe("?project=alpha");
	});

	it("keeps showing the address's project on the board", async () => {
		window.history.replaceState(null, "", "/ui/w/acme/p/orch/board?project=alpha");
		chooseProject("alpha");
		const fake = drawn();
		const button = await screen.findByRole("button", { name: "alpha" });
		fireEvent.click(button);
		fireEvent.click(screen.getByRole("option", { name: /Zebra work/ }));
		expect(selectedProject()).toBe("zebra");
		expect(fake.navigations).toEqual(["/p/orch/board?project=zebra"]);
	});

	it("says Choose a project when the address names one that is not available", async () => {
		window.history.replaceState(null, "", "/ui/p/orch/board?project=gone");
		chooseProject("alpha");
		drawn();
		const button = await screen.findByRole("button", { name: "Choose a project" });
		expect(button.textContent).not.toContain("alpha");
		expect(screen.queryByRole("button", { name: "alpha" })).toBeNull();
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
