import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { taskCrumbs } from "./crumbs";
import { FeaturePage } from "./feature/feature";
import { LinkChip } from "./linkChip";
import { chooseProject, selectedProject, setProjectCount } from "./stores/project";
import { TaskPage } from "./task/task";
import { fakeCtx, settle } from "./testing/fake";

const SEVERAL = { projects: [{ name: "attic" }, { name: "garden" }, { name: "house" }] };

/** udl with three projects, each with a feature `1` and a task `1.1`: a key alone is refused. */
function udl(projects: object = SEVERAL) {
	const several = projects === SEVERAL;
	return fakeCtx((name, request) => {
		if (name === "orch_list_projects") {
			return projects as never;
		}
		const project = (request as { project?: string }).project ?? (several ? "" : "garden");
		const feature = { key: "1", project, title: `The ${project}`, status: "active", spec: "" };
		if (name === "orch_get_feature" || name === "orch_get_task") {
			if (project === "") {
				throw new Error("Which project? udl has 3 (attic, garden, house)");
			}
			const task = { key: "1.1", feature: "1", project, title: `In the ${project}`, state: "open" };
			return (
				name === "orch_get_feature"
					? { feature, totals: {}, tasks: [], links: [], notes: [] }
					: { task, feature, links: [], notes: [], questions: [] }
			) as never;
		}
		return {} as never;
	});
}

const PAGES = [
	{ what: "feature", Page: FeaturePage, path: "features/$key", key: "1", said: "The" },
	{ what: "task", Page: TaskPage, path: "tasks/$key", key: "1.1", said: "In the" },
] as const;

beforeEach(() => {
	localStorage.clear();
});

afterEach(() => {
	localStorage.clear();
	setProjectCount(0);
	window.history.replaceState(null, "", "/");
});

describe.each(PAGES)("a $what's page with several projects (45.51)", (one) => {
	const { Page, path, key, said, what } = one;
	const address = `/ui/w/acme/p/orch/${what}s/${key}`;
	const asked = (fake: ReturnType<typeof udl>) =>
		fake.calls.filter((call) => call.name === `orch_get_${what}`).map((call) => call.request);
	const title = (project: string) =>
		screen.findByRole("heading", { level: 2, name: `${said} ${project}` });

	it("shows the one of the project its address names, and chooses that project", async () => {
		window.history.replaceState(null, "", `${address}?project=house`);
		chooseProject("attic");
		const fake = udl();
		render(<Page ctx={fake.ctx} params={{ key }} path={path} search={{ project: "house" }} />);
		await title("house");
		expect(asked(fake)).toEqual([{ key, project: "house" }]);
		await waitFor(() => expect(selectedProject()).toBe("house"));
	});

	it("shows the chosen project's without one in its address, and puts it there", async () => {
		window.history.replaceState(null, "", `${address}#notes`);
		chooseProject("garden");
		const fake = udl();
		render(<Page ctx={fake.ctx} params={{ key }} path={path} search={{}} />);
		await title("garden");
		expect(asked(fake)).toEqual([{ key, project: "garden" }]);
		expect(`${window.location.search}${window.location.hash}`).toBe("?project=garden#notes");
	});

	it("shows the first project's when none was chosen", async () => {
		window.history.replaceState(null, "", address);
		const fake = udl();
		render(<Page ctx={fake.ctx} params={{ key }} path={path} search={{}} />);
		await title("attic");
	});

	it("stays on its own item when another project is chosen in the menu", async () => {
		window.history.replaceState(null, "", address);
		chooseProject("garden");
		const fake = udl();
		render(<Page ctx={fake.ctx} params={{ key }} path={path} search={{}} />);
		await title("garden");
		act(() => chooseProject("attic"));
		await settle();
		await title("garden");
		expect(asked(fake)).toHaveLength(1);
		expect(selectedProject()).toBe("attic");
	});

	it("names no project when there is one, and leaves the address alone", async () => {
		window.history.replaceState(null, "", address);
		const fake = udl({ projects: [{ name: "garden" }] });
		render(<Page ctx={fake.ctx} params={{ key }} path={path} search={{}} />);
		await title("garden");
		expect(asked(fake)).toEqual([{ key }]);
		expect(window.location.search).toBe("");
	});

	it("still asks when the projects cannot be read", async () => {
		window.history.replaceState(null, "", address);
		const answers = udl({ projects: [] });
		const fake = fakeCtx((name, request) => {
			if (name === "orch_list_projects") {
				throw new Error("not now");
			}
			return answers.ctx.call(name, request) as never;
		});
		render(<Page ctx={fake.ctx} params={{ key }} path={path} search={{}} />);
		await title("garden");
	});
});

describe("a link to a feature or a task (45.51)", () => {
	it("names its project when there are several", () => {
		const feature = { key: "1", title: "Beds", project: "garden" };
		const hrefs = () => {
			const { unmount } = render(
				<>
					<LinkChip kind="task" url="udl:task/garden/1.1" />
					<LinkChip kind="feature" url="udl:1" />
				</>,
			);
			const links = screen.getAllByRole("link").map((link) => link.getAttribute("href"));
			unmount();
			return [...links, taskCrumbs("1.1", null, feature)[2]?.href];
		};
		setProjectCount(1);
		expect(hrefs()).toEqual([
			"/ui/p/orch/tasks/1.1",
			expect.stringMatching(/^\/ui\/p\/orch\/features\/[^?]+$/),
			"/ui/p/orch/features/1",
		]);
		setProjectCount(2);
		expect(hrefs()).toEqual([
			"/ui/p/orch/tasks/1.1?project=garden",
			expect.stringMatching(/^\/ui\/p\/orch\/features\/[^?]+$/),
			"/ui/p/orch/features/1?project=garden",
		]);
	});
});
