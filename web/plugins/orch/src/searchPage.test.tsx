import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { SearchPage } from "./searchPage";
import { fakeCtx } from "./testing/fake";

/** What `orch_search` answers for `tag:bug`: two tasks, newest change first. */
const FOUND = {
	project: "udl",
	query: "tag:bug",
	tasks: [
		{ key: "26.2", title: "The importer", feature: "26", state: "open", tags: ["bug"] },
		{ key: "26.1", title: "Projects", feature: "26", state: "merged", tags: ["bug", "docs"] },
	],
};

describe("<SearchPage>", () => {
	it("lists what was found, each a link to its task, with its feature and state", async () => {
		const fake = fakeCtx((name) => (name === "orch_search" ? FOUND : {}));
		const ctx = fake.ctx;
		render(<SearchPage ctx={ctx} path="search" params={{}} search={{ q: "tag:bug" }} />);

		const link = await screen.findByRole("link", { name: "26.2 The importer" });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/26.2");
		expect(screen.getByText(/feature 26 · open/)).toBeDefined();
	});

	it("draws the tag chips of what it found, each a link to its search", async () => {
		const fake = fakeCtx((name) => (name === "orch_search" ? FOUND : {}));
		const ctx = fake.ctx;
		render(<SearchPage ctx={ctx} path="search" params={{}} search={{ q: "tag:bug" }} />);

		const chip = await screen.findByTitle("Every task tagged docs");
		expect(chip.getAttribute("href")).toBe("/ui/p/orch/search?q=tag%3Adocs");
	});

	it("asks orch_search for a numeric task key as written", async () => {
		const fake = fakeCtx((name, request) => ({
			project: "udl",
			query: name === "orch_search" ? (request.query ?? "") : "",
			tasks: [],
		}));
		render(<SearchPage ctx={fake.ctx} path="search" params={{}} search={{ q: "42.8" }} />);

		await screen.findByText("Nothing says 42.8.");
		expect(fake.calls).toContainEqual({
			name: "orch_search",
			request: { query: "42.8", project: "udl" },
		});
	});

	it("says when nothing says the query", async () => {
		const fake = fakeCtx(() => ({ project: "udl", query: "nothing", tasks: [] }));
		const ctx = fake.ctx;
		render(<SearchPage ctx={ctx} path="search" params={{}} search={{ q: "nothing" }} />);

		expect(await screen.findByText("Nothing says nothing.")).toBeDefined();
	});

	it("asks for nothing until there is a query, and says how to ask", () => {
		const fake = fakeCtx(() => ({}));
		render(<SearchPage ctx={fake.ctx} path="search" params={{}} search={{}} />);

		expect(fake.calls.map((one) => one.name)).not.toContain("orch_search");
		expect(screen.getByText(/tag:bug/)).toBeDefined();
	});
});
