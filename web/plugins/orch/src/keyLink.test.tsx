import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { KeyLink } from "./keyLink";
import { setProjectCount } from "./stores/project";

describe("<KeyLink>", () => {
	it("links a task, a feature or a question to its own page", () => {
		render(
			<>
				<KeyLink kind="task" label="29.2" />
				<KeyLink kind="feature" label="29" />
				<KeyLink kind="question" label="Q-8" />
			</>,
		);

		expect(screen.getByRole("link", { name: "29.2" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/29.2",
		);
		expect(screen.getByRole("link", { name: "29" }).getAttribute("href")).toBe(
			"/ui/p/orch/features/29",
		);
		expect(screen.getByRole("link", { name: "Q-8" }).getAttribute("href")).toBe(
			"/ui/p/orch/questions/Q-8",
		);
	});

	it("is mono, as a key is", () => {
		render(<KeyLink kind="task" label="29.2" />);

		expect(screen.getByText("29.2").className).toContain("font-mono");
	});

	it("adds ?project= only when there is more than one project to choose from", () => {
		setProjectCount(1);
		const { rerender } = render(<KeyLink kind="task" label="29.2" project="only" />);
		expect(screen.getByRole("link", { name: "29.2" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/29.2",
		);
		setProjectCount(2);
		rerender(<KeyLink kind="task" label="29.2" project="two" />);
		expect(screen.getByRole("link", { name: "29.2" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/29.2?project=two",
		);
		setProjectCount(0);
	});

	it("keeps a key with a slash in it whole", () => {
		render(<KeyLink kind="task" label="a/b" />);

		expect(screen.getByRole("link", { name: "a/b" }).getAttribute("href")).toBe(
			"/ui/p/orch/tasks/a%2Fb",
		);
	});

	it("links an action to the To action page at its own row, with its project and workspace", () => {
		setProjectCount(2);
		window.history.replaceState({}, "", "/ui/w/acme/p/orch/inbox");
		try {
			render(<KeyLink kind="action" label="A-1" project="udl" />);

			expect(screen.getByRole("link", { name: "A-1" }).getAttribute("href")).toBe(
				"/ui/w/acme/p/orch/actions?project=udl#A-1",
			);
		} finally {
			window.history.replaceState({}, "", "/");
			setProjectCount(0);
		}
	});
});

describe("<KeyLink>, with what the page is called", () => {
	it("is one link: the key in mono, then its title", () => {
		render(<KeyLink kind="task" label="29.13" title="Titles as links" />);

		const link = screen.getByRole("link", { name: "29.13 Titles as links" });
		expect(link.getAttribute("href")).toBe("/ui/p/orch/tasks/29.13");
		expect(link.querySelector(".font-mono")?.textContent).toBe("29.13");
	});

	it("stays the key alone when the page does not know its title", () => {
		render(<KeyLink kind="feature" label="29" title="" />);

		expect(screen.getByRole("link", { name: "29" }).getAttribute("href")).toBe(
			"/ui/p/orch/features/29",
		);
	});
});
