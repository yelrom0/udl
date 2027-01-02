import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { OpenTasks } from "./agents/openTasks";
import { Queue } from "./agents/queue";
import { taskCrumbs } from "./crumbs";
import { FeaturePage } from "./feature/feature";
import { InboxPage } from "./inbox/inbox";
import { LinkChip } from "./linkChip";
import { ActionsPageView } from "./merge/page";
import { mergeListOf } from "./model";
import { ModelActivity } from "./modelActivity";
import { ProgressPage } from "./progress/progress";
import { SearchPage } from "./searchPage";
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

/** Where each link to a feature's, a task's or a question's page goes, as it is drawn. */
function itemLinks(): string[] {
	return screen
		.getAllByRole("link")
		.map((link) => link.getAttribute("href") ?? "")
		.filter((href) => /\/p\/orch\/(tasks|features|questions)\/./.test(href));
}

const ACTION = { key: "A-1", title: "Water", when: "now", after: "1.3", task: "1.2", notes: [] };
const PULL = { task: "1.4", feature: "1", title: "Hose", number: 7, url: "https://x.test/pull/7" };

/** What udl answers in the project `garden`, one of three. */
const IN_GARDEN: Record<string, unknown> = {
	orch_list_projects: SEVERAL,
	orch_get_feature: {
		feature: { key: "1", project: "garden", title: "Beds", status: "active", spec: "" },
		tasks: [{ key: "1.1", feature: "1", title: "Dig", state: "open" }],
	},
	orch_get_task: {
		task: { key: "1.1", title: "Dig", state: "blocked", needs: ["1.2"], blocked_on: "Q-1" },
		feature: { key: "1", project: "garden", title: "Beds" },
		questions: [
			{ key: "Q-1", title: "Which spade?" },
			{ key: "Q-2", title: "How deep?" },
		],
	},
	orch_list_tasks: { tasks: [{ key: "1.3", title: "Plant", needs: ["1.1"] }] },
	orch_search: { project: "garden", tasks: [{ key: "1.1", title: "Dig", feature: "1" }] },
	orch_progress: {
		project: "garden",
		features: [{ key: "1", title: "Beds", points: 3, merged: 1 }],
		recent: [{ key: "1.1", title: "Dig", size: "S", estimate: "PT1H", actual: "PT2H" }],
	},
	orch_inbox: {
		project: "garden",
		actions: [ACTION],
		merge: { project: "garden", ready: [PULL], coming: [], held: [], done: [] },
		answers: [
			{ run: "r1", project: "garden", owner_kind: "task", owner_key: "1.1", name: "sonnet" },
			{ run: "r2", project: "garden", owner_kind: "question", owner_key: "Q-1", name: "sonnet" },
		],
	},
	orch_model_activity: {
		now: [{ kind: "task", key: "1.1", title: "Dig", project: "garden", agent: "a" }],
		recent: [],
		total: 1,
	},
};

const MODEL = { provider: "p", name: "m", kind: "", project: "", onFilter: () => {} };

describe("every page's links to a feature, a task or a question (45.51)", () => {
	const fake = () => fakeCtx((name) => (IN_GARDEN[name] ?? {}) as never);
	const search = { project: "garden" };
	const queued = { key: "1.1", project: "garden", feature: "1", title: "Dig", state: "queued" };
	const open = { ...queued, state: "idle", waits_for: null, since: null, job: "j", pull: null };

	it.each([
		["a feature's", 1, () => <FeaturePage {...of("features/$key", "1")} />],
		["a task's", 5, () => <TaskPage {...of("tasks/$key", "1.1")} />],
		["the search", 1, () => <SearchPage {...of("search")} search={{ ...search, q: "dig" }} />],
		["the progress", 2, () => <ProgressPage {...of("progress")} />],
		["the inbox", 3, () => <InboxPage {...of("inbox")} />],
		["the to-action", 1, () => <ActionsPageView {...of("actions")} />],
		["a model's", 1, () => <ModelActivity {...MODEL} ctx={fake().ctx} />],
		[
			"an agent's open tasks",
			2,
			() => <OpenTasks label="Open" tasks={[{ ...open, stacked_on: null }]} />,
		],
		[
			"an agent's queue",
			1,
			() => (
				<Queue
					agent="a"
					ctx={fake().ctx}
					entries={[{ ...queued, position: 0 }]}
					hoursPerPoint={null}
					merge={mergeListOf(undefined)}
					refresh={async () => {}}
					tasks={[]}
				/>
			),
		],
	] as const)("%s page names the project in each", async (_page, least, draw) => {
		setProjectCount(3);
		render(draw());
		await waitFor(() => expect(itemLinks().length).toBeGreaterThanOrEqual(least));
		expect(itemLinks().filter((href) => !/\?project=garden(#|$)/.test(href))).toEqual([]);
	});

	function of(path: string, key?: string) {
		return { ctx: fake().ctx, params: key === undefined ? {} : { key }, path, search } as {
			ctx: ReturnType<typeof fake>["ctx"];
			params: Record<string, string>;
			path: string;
			search: Record<string, string>;
		};
	}
});
