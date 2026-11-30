import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { pages } from "./pages";
import { fakeCtx } from "./testing/fake";

/** What each route's own key is called, so every page is drawn as a link to it would draw it. */
const PARAMS: Readonly<Record<string, Record<string, string>>> = {
	"features/$key": { key: "29" },
	"tasks/$key": { key: "29.13" },
	"agents/$name": { name: "deepseek-a" },
	"questions/$key": { key: "Q-8" },
};

describe("every page the plugin draws", () => {
	for (const [route, Draw] of Object.entries(pages)) {
		it(`says where the reader is: ${route}`, async () => {
			// (Every read answers nothing: a page says where it is before it says anything else.)
			const fake = fakeCtx(() => ({}) as never);
			render(<Draw ctx={fake.ctx} params={PARAMS[route] ?? {}} path={route} search={{}} />);

			const nav = await screen.findByRole("navigation", { name: "Breadcrumb" });
			expect(nav.textContent).toContain("Inbox");
			// (The last crumb is the page itself: the only one that is not a link.)
			const crumbs = nav.querySelectorAll("li");
			expect(crumbs.length).toBeGreaterThan(0);
			const last = crumbs[crumbs.length - 1];
			expect(last?.querySelector("a")).toBeNull();
		});
	}
});
