/**
 * The header's shield (45.46): what changed about a person's access that they have not read yet.
 * It says what it is about before they go anywhere, and goes once they have read it.
 */

import { act, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { publishChange } from "../plugins/changes";
import { AccessNews } from "./AccessNews";
import type { AccessNoticeInfo } from "./api";
import { usePeople } from "./store";

let serial = 0;
function news(what: string, over: Partial<AccessNoticeInfo> = {}): AccessNoticeInfo {
	serial += 1;
	return {
		id: `n${serial}`,
		what,
		workspace: null,
		by: "owner",
		at: new Date(Date.now() - serial * 60_000).toISOString(),
		seen: false,
		...over,
	};
}

/** A hub with these notices; `calls` are the bodies of "mark as read". */
function hub(start: readonly AccessNoticeInfo[]) {
	const state = { notices: [...start], reads: 0, marked: [] as unknown[], refuse: "" };
	const json = (status: number, body: unknown) =>
		new Response(JSON.stringify(body), {
			status,
			headers: { "Content-Type": "application/json" },
		});
	vi.stubGlobal(
		"fetch",
		vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
			if (String(input).endsWith("/hub/notices/seen")) {
				if (state.refuse !== "") {
					return json(500, { detail: state.refuse });
				}
				const body = JSON.parse(String(init?.body)) as { until: string };
				state.marked.push(body);
				state.notices = state.notices.map((one) =>
					one.at <= body.until ? { ...one, seen: true } : one,
				);
				return json(200, { marked: 1, unseen: 0 });
			}
			state.reads += 1;
			return json(200, {
				notices: state.notices,
				unseen: state.notices.filter((one) => !one.seen).length,
			});
		}),
	);
	return state;
}

async function open(): Promise<HTMLElement> {
	fireEvent.click(await screen.findByRole("button", { name: /^News about your access/ }));
	return screen.getByRole("dialog", { name: "News about your access" });
}

beforeEach(() => {
	serial = 0;
	usePeople.setState({ viewer: "person", notices: null, noticesProblem: null });
});

afterEach(() => {
	usePeople.getState().resetPeople();
	vi.unstubAllGlobals();
});

describe("the news about a person's access", () => {
	it("shows news that come while the page is open, whichever workspace they are about", async () => {
		const state = hub([]);
		render(<AccessNews />);
		await waitFor(() => expect(state.reads).toBe(1));
		expect(screen.queryByRole("button")).toBeNull();

		state.notices = [news("role_changed", { workspace: "acme" })];
		act(() => {
			publishChange({ workspace: "acme", kind: "access_notice", resource: "user:1" });
		});

		expect(
			await screen.findByRole("button", { name: "News about your access, 1 unread" }),
		).toBeTruthy();
	});

	it("reads nothing when nobody is signed in as a person", () => {
		const state = hub([news("role_changed")]);
		usePeople.setState({ viewer: "key" });
		render(<AccessNews />);
		act(() => {
			publishChange({ workspace: "acme", kind: "access_notice", resource: "user:1" });
		});
		expect(state.reads).toBe(0);
	});

	it("says what it is about, with the number of unread entries", async () => {
		hub([news("role_changed"), news("passkey_added"), news("member_added", { seen: true })]);
		const { container } = render(<AccessNews />);

		const button = await screen.findByRole("button", { name: "News about your access, 2 unread" });
		expect(button.getAttribute("title")).toBe("News about your access, 2 unread");
		expect(container.querySelector(".badge")?.textContent).toBe("2");
		expect(container.querySelector(".badge")?.classList.contains("badge-warning")).toBe(true);
	});

	it("isn't there when everything is read, and not for a sign-in with the hub's key", async () => {
		const state = hub([news("role_changed", { seen: true })]);
		render(<AccessNews />);
		await waitFor(() => expect(state.reads).toBe(1));
		expect(screen.queryByRole("button")).toBeNull();

		act(() => usePeople.setState({ viewer: "key", notices: [news("role_changed")] }));
		expect(screen.queryByRole("button")).toBeNull();
		expect(state.reads).toBe(1);
	});

	it("names each unread entry, newest first, and says that there may be nothing to do", async () => {
		hub([
			news("signed_in_elsewhere", { by: "Firefox on Linux" }),
			news("role_changed", { workspace: "liively", by: "alice" }),
			news("member_added", { workspace: "old", seen: true }),
		]);
		render(<AccessNews />);

		const panel = await open();

		expect(within(panel).getByText("Nothing to do if you recognise these.")).toBeTruthy();
		const items = within(panel).getAllByRole("listitem");
		expect(items).toHaveLength(2);
		expect(items[0]?.textContent).toContain("Another device was signed in to your account");
		expect(items[0]?.textContent).toContain("With Firefox on Linux");
		expect(items[1]?.textContent).toContain("Your role in a workspace changed: liively");
		expect(items[1]?.textContent).toContain("By alice");
		expect(items[1]?.querySelector("time")).not.toBeNull();
	});

	it("leads from a sign-in to the sessions and from a password to its card, and nowhere else", async () => {
		hub([news("signed_in_elsewhere"), news("password_added"), news("role_changed")]);
		render(<AccessNews />);

		const items = within(await open()).getAllByRole("listitem");

		const where = items.map((one) =>
			within(one)
				.queryByRole("link", { name: /^Not you\?/ })
				?.getAttribute("href"),
		);
		expect(where).toEqual(["/ui/account#sessions", "/ui/account#password", undefined]);
	});

	it("lists five at most and says how many more there are, with the way to all of them", async () => {
		hub(Array.from({ length: 8 }, () => news("role_changed")));
		render(<AccessNews />);

		const panel = await open();

		expect(within(panel).getAllByRole("listitem")).toHaveLength(5);
		const more = within(panel).getByRole("link", { name: "and 3 more" });
		expect(more.getAttribute("href")).toBe("/ui/account#access-news");
		const all = within(panel).getByRole("link", { name: "See all" });
		expect(all.getAttribute("href")).toBe("/ui/account#access-news");
	});

	it("says no number of others when all are listed", async () => {
		hub(Array.from({ length: 5 }, () => news("role_changed")));
		render(<AccessNews />);
		expect(within(await open()).queryByText(/more$/)).toBeNull();
	});

	it("goes once the entries are marked as read, up to the newest one shown", async () => {
		const shown = [news("signed_in_elsewhere"), news("role_changed")];
		const state = hub(shown);
		const main = document.createElement("main");
		main.id = "main";
		main.tabIndex = -1;
		document.body.append(main);
		render(<AccessNews />);

		fireEvent.click(within(await open()).getByRole("button", { name: "Mark as read" }));

		await waitFor(() => expect(screen.queryByRole("button")).toBeNull());
		expect(screen.queryByRole("dialog")).toBeNull();
		expect(state.marked).toEqual([{ until: shown[0]?.at }]);
		// (The button that had the focus is gone: the keyboard goes on from the page.)
		expect(document.activeElement).toBe(main);
		main.remove();
	});

	it("keeps an entry that came while the list was open", async () => {
		const state = hub([news("role_changed")]);
		render(<AccessNews />);
		const panel = await open();
		const late = news("password_added", { at: new Date(Date.now() + 1000).toISOString() });
		state.notices = [late, ...state.notices];

		fireEvent.click(within(panel).getByRole("button", { name: "Mark as read" }));

		expect(
			await screen.findByRole("button", { name: "News about your access, 1 unread" }),
		).toBeTruthy();
		const left = within(screen.getByRole("dialog")).getAllByRole("listitem");
		expect(left.map((one) => one.textContent)).toEqual([
			expect.stringContaining("A password was added to your account"),
		]);
	});

	it("goes also when the list can't be read again after marking", async () => {
		const state = hub([news("role_changed")]);
		render(<AccessNews />);
		const panel = await open();
		await waitFor(() => expect(state.reads).toBe(2));
		vi.stubGlobal(
			"fetch",
			vi.fn(async (input: RequestInfo | URL) =>
				String(input).endsWith("/seen")
					? new Response(JSON.stringify({ marked: 1, unseen: 0 }), {
							status: 200,
							headers: { "Content-Type": "application/json" },
						})
					: new Response("{}", { status: 500 }),
			),
		);

		fireEvent.click(within(panel).getByRole("button", { name: "Mark as read" }));

		await waitFor(() => expect(screen.queryByRole("button")).toBeNull());
	});

	it("says in the server's words why the entries couldn't be marked, and keeps them", async () => {
		const state = hub([news("role_changed")]);
		state.refuse = "The hub is busy.";
		render(<AccessNews />);
		const panel = await open();

		fireEvent.click(within(panel).getByRole("button", { name: "Mark as read" }));

		expect((await within(panel).findByRole("alert")).textContent).toContain("The hub is busy.");
		expect(within(panel).getAllByRole("listitem")).toHaveLength(1);
		const mark = within(panel).getByRole("button", { name: "Mark as read" });
		expect(mark.hasAttribute("disabled")).toBe(false);
		state.refuse = "";
		fireEvent.click(mark);
		await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());
	});

	it("reads the list again when it opens", async () => {
		const state = hub([news("role_changed")]);
		render(<AccessNews />);
		await screen.findByRole("button", { name: /1 unread/ });
		state.notices = [news("password_added"), ...state.notices];

		await open();

		expect(await screen.findByText("A password was added to your account")).toBeTruthy();
	});

	it("keeps what it knew when the list can't be read again", async () => {
		hub([news("role_changed")]);
		render(<AccessNews />);
		await screen.findByRole("button", { name: /1 unread/ });
		vi.stubGlobal(
			"fetch",
			vi.fn(async () => new Response("{}", { status: 500 })),
		);

		expect(within(await open()).getAllByRole("listitem")).toHaveLength(1);
		await waitFor(() => expect(usePeople.getState().noticesProblem).not.toBeNull());
		expect(screen.getAllByRole("listitem")).toHaveLength(1);
	});
});
