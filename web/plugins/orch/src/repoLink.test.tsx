import { render, screen } from "@testing-library/react";
import type { JsonObject } from "@udl/ui-sdk";
import { describe, expect, it } from "vitest";
import { RepoLink } from "./repoLink";
import { fakeCtx, settle } from "./testing/fake";

function answering(repos: readonly { name: string; github: string }[]): ReturnType<typeof fakeCtx> {
	return fakeCtx((name): JsonObject => {
		if (name !== "orch_get_project") {
			return {};
		}
		return { name: "udl", repos: repos.map((one) => ({ name: one.name, github: one.github })) };
	});
}

describe("<RepoLink>", () => {
	it("links a task's own repo to GitHub", async () => {
		const fake = answering([{ name: "udl", github: "yelrom0/udl" }]);
		render(<RepoLink ctx={fake.ctx} project="udl" repo="udl" />);

		await settle();
		const link = await screen.findByRole("link", { name: "yelrom0/udl" });
		expect(link.getAttribute("href")).toBe("https://github.com/yelrom0/udl");
		expect(link.getAttribute("target")).toBe("_blank");
		expect(link.getAttribute("rel")).toBe("noopener noreferrer");
	});

	it("links a project's only repo for a feature or question without one of its own", async () => {
		const fake = answering([{ name: "udl", github: "yelrom0/udl" }]);
		render(<RepoLink ctx={fake.ctx} project="udl" />);

		await settle();
		expect((await screen.findByRole("link", { name: "yelrom0/udl" })).getAttribute("href")).toBe(
			"https://github.com/yelrom0/udl",
		);
	});

	it("picks the task's repo among several, and shows none when it is not known", async () => {
		const fake = answering([
			{ name: "web", github: "acme/web" },
			{ name: "api", github: "acme/api" },
		]);
		const { rerender } = render(<RepoLink ctx={fake.ctx} project="udl" repo="api" />);

		await settle();
		expect((await screen.findByRole("link", { name: "acme/api" })).getAttribute("href")).toBe(
			"https://github.com/acme/api",
		);
		rerender(<RepoLink ctx={fake.ctx} project="udl" />);
		expect(screen.queryByRole("link")).toBeNull();
	});

	it("shows nothing when the project has no repository", async () => {
		const fake = answering([]);
		render(<RepoLink ctx={fake.ctx} project="udl" />);

		await settle();
		expect(screen.queryByRole("link")).toBeNull();
	});

	it("links a repo slug directly and matches a name ignoring case", async () => {
		const fake = answering([{ name: "web", github: "Acme/Web" }]);
		const direct = render(<RepoLink ctx={fake.ctx} project="udl" repo="Acme/Web" />);
		expect(screen.getByRole("link", { name: "Acme/Web" }).getAttribute("href")).toBe(
			"https://github.com/Acme/Web",
		);
		direct.unmount();
		const named = answering([{ name: "web", github: "Acme/Web" }]);
		render(<RepoLink ctx={named.ctx} project="udl" repo="ACME/WEB" />);
		await settle();
		expect((await screen.findByRole("link", { name: "ACME/WEB" })).getAttribute("href")).toBe(
			"https://github.com/ACME/WEB",
		);
	});

	it("shows nothing for an unknown repo name", async () => {
		const fake = answering([{ name: "web", github: "Acme/Web" }]);
		render(<RepoLink ctx={fake.ctx} project="udl" repo="missing" />);
		await settle();
		expect(screen.queryByRole("link")).toBeNull();
	});

	it("shows nothing without a context or when the read fails", async () => {
		const { rerender } = render(<RepoLink project="udl" repo="web" />);
		expect(screen.queryByRole("link")).toBeNull();
		const failing = {
			...fakeCtx(() => ({})).ctx,
			call: () => Promise.reject(new Error("down")),
		};
		rerender(<RepoLink ctx={failing} project="udl" repo="web" />);
		await settle();
		expect(screen.queryByRole("link")).toBeNull();
	});
});
