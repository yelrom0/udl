import { act, renderHook } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import {
	aboutItem,
	aboutLabel,
	clearPlace,
	draftKey,
	isWindowPath,
	parseAbout,
	placeKey,
	putInComment,
	readDraft,
	readPlace,
	readReturn,
	rememberCommentChat,
	rememberPanelChat,
	sendReturn,
	setCurrentAbout,
	setPlace,
	showInPanel,
	subscribeDraft,
	subscribePick,
	subscribePlace,
	subscribeReturn,
	useChatPlace,
	useCurrentAbout,
	writeDraft,
} from "./chatLink";

describe("chatLink (66.4)", () => {
	it("inserts and replaces an item's draft and keeps its mentions", () => {
		localStorage.clear();
		putInComment("task:udl:1", "First line");
		const inserted = putInComment("task:udl:1", "Second @sonnet");
		expect(inserted.text).toBe("First line\nSecond @sonnet");
		expect(inserted.mentions).toEqual(["sonnet"]);
		const replaced = putInComment("task:udl:1", "Only this", "replace");
		expect(replaced.text).toBe("Only this");
		expect(readDraft("task:udl:1")?.mentions).toEqual(["sonnet"]);
	});

	it("claims, moves and clears a chat's place", () => {
		localStorage.clear();
		expect(readPlace("c-1")).toBeNull();
		setPlace("c-1", "box");
		expect(readPlace("c-1")).toBe("box");
		clearPlace("c-1");
		expect(readPlace("c-1")).toBeNull();
	});

	it("keeps a workspace's draft, place and remembered chat apart from default's", () => {
		localStorage.clear();
		window.history.pushState({}, "", "/ui/w/udl/p/orch/tasks/1");
		writeDraft("task:1", { text: "In udl", kind: "progress", reply_to: null, mentions: [] });
		setPlace("c-1", "panel");
		rememberCommentChat("task:1", "c-1");
		rememberPanelChat("c-1");
		expect(localStorage.getItem("udl-comments-draft:task:1:udl")).not.toBeNull();
		expect(localStorage.getItem("udl-comments-draft:task:1")).toBeNull();
		expect(localStorage.getItem("udl-chat-place:c-1:udl")).toBe("panel");
		expect(localStorage.getItem("udl-chat-place:c-1")).toBeNull();
		expect(localStorage.getItem("udl-comments-chat:task:1:udl")).toBe("c-1");
		expect(localStorage.getItem("udl-comments-chat:task:1")).toBeNull();
		expect(localStorage.getItem("udl.orch.chat:udl")).toBe("c-1");
		expect(localStorage.getItem("udl.orch.chat")).toBeNull();
		expect(isWindowPath()).toBe(false);
		window.history.pushState({}, "", "/ui/w/udl/panel/orch/chat");
		expect(isWindowPath()).toBe(true);
		window.history.pushState({}, "", "/ui/w/default/p/orch/tasks/1");
		expect(readDraft("task:1")).toBeNull();
		expect(readPlace("c-1")).toBeNull();
		window.history.pushState({}, "", "/");
	});

	it("tells a listener which chat the panel was asked to show", () => {
		localStorage.clear();
		const picked: string[] = [];
		const stop = subscribePick((chat) => picked.push(chat));
		showInPanel("c-7");
		stop();
		expect(picked).toEqual(["c-7"]);
	});
});

describe("chatLink storage edge cases (66.4)", () => {
	it("reads malformed drafts as absent and drops empty ones", () => {
		localStorage.clear();
		localStorage.setItem(draftKey("task:udl:2"), "{not json");
		expect(readDraft("task:udl:2")).toBeNull();
		localStorage.setItem(draftKey("task:udl:2"), JSON.stringify(null));
		expect(readDraft("task:udl:2")).toBeNull();
		localStorage.setItem(
			draftKey("task:udl:2"),
			JSON.stringify({ text: 3, kind: 4, mentions: [1, "a"] }),
		);
		expect(readDraft("task:udl:2")).toEqual({
			text: "",
			kind: "progress",
			reply_to: null,
			mentions: ["a"],
		});
		writeDraft("task:udl:2", { text: "  ", kind: "progress", reply_to: null, mentions: [] });
		expect(localStorage.getItem(draftKey("task:udl:2"))).toBeNull();
		expect(draftKey(undefined)).toBe("udl-comments-draft:page");
	});

	it("joins inserted text after a space without a newline and keeps trailing punctuation out of mentions", () => {
		localStorage.clear();
		putInComment(undefined, "One @sonnet ");
		const next = putInComment(undefined, "Two @gpt-5. ");
		expect(next.text).toBe("One @sonnet Two @gpt-5. ");
		expect(next.mentions).toEqual(["sonnet", "gpt-5"]);
		const replaced = putInComment(undefined, "Fresh", "replace");
		expect(replaced.text).toBe("Fresh");
		expect(replaced.kind).toBe("progress");
	});

	it("notifies draft listeners for matching custom and storage events only", () => {
		localStorage.clear();
		const changes: number[] = [];
		const stop = subscribeDraft("task:udl:3", () => changes.push(1));
		window.dispatchEvent(new CustomEvent("udl:comments-draft", { detail: { item: "task:udl:9" } }));
		expect(changes).toEqual([]);
		window.dispatchEvent(new CustomEvent("udl:comments-draft", { detail: {} }));
		window.dispatchEvent(new CustomEvent("udl:comments-draft", { detail: { item: "task:udl:3" } }));
		window.dispatchEvent(new StorageEvent("storage", { key: "other" }));
		window.dispatchEvent(new StorageEvent("storage", { key: null }));
		window.dispatchEvent(new StorageEvent("storage", { key: draftKey("task:udl:3") }));
		stop();
		window.dispatchEvent(new CustomEvent("udl:comments-draft", { detail: { item: "task:udl:3" } }));
		expect(changes.length).toBe(4);
	});

	it("reads and writes a chat's place with place listeners and the hook", () => {
		localStorage.clear();
		localStorage.setItem(placeKey("c-2"), "elsewhere");
		expect(readPlace("c-2")).toBeNull();
		const seen: string[] = [];
		const stop = subscribePlace("c-2", () => seen.push(readPlace("c-2") ?? "none"));
		window.dispatchEvent(new CustomEvent("udl:chat-place", { detail: { chat: "other" } }));
		setPlace("c-2", "panel");
		window.dispatchEvent(new StorageEvent("storage", { key: null }));
		window.dispatchEvent(new StorageEvent("storage", { key: "other" }));
		stop();
		expect(seen).toEqual(["panel", "panel"]);
		const { result, rerender } = renderHook(({ chat }) => useChatPlace(chat), {
			initialProps: { chat: "c-2" },
		});
		expect(result.current).toBe("panel");
		act(() => setPlace("c-2", "box"));
		expect(result.current).toBe("box");
		rerender({ chat: "" });
		expect(result.current).toBeNull();
		clearPlace("c-2");
		expect(localStorage.getItem(placeKey("c-2"))).toBeNull();
	});

	it("handles the return signal and pick events", () => {
		localStorage.clear();
		expect(readReturn()).toBeNull();
		localStorage.setItem("udl-chat-return", "{bad");
		expect(readReturn()).toBeNull();
		localStorage.setItem("udl-chat-return", JSON.stringify({ chat: 1, at: 2 }));
		expect(readReturn()).toBeNull();
		const returns: string[] = [];
		const stopReturn = subscribeReturn("c-3", () => returns.push("yes"));
		sendReturn("c-3");
		window.dispatchEvent(new StorageEvent("storage", { key: "other" }));
		window.dispatchEvent(new StorageEvent("storage", { key: "udl-chat-return" }));
		window.dispatchEvent(new CustomEvent("udl:chat-return", { detail: { chat: "other", at: 1 } }));
		localStorage.setItem("udl-chat-return", JSON.stringify({ chat: "other", at: 1 }));
		window.dispatchEvent(new StorageEvent("storage", { key: "udl-chat-return" }));
		expect(returns).toEqual(["yes", "yes"]);
		stopReturn();
		sendReturn("c-3");
		expect(returns.length).toBe(2);
		expect(readReturn()?.chat).toBe("c-3");

		const picked: string[] = [];
		const stopPick = subscribePick((chat) => picked.push(chat));
		window.dispatchEvent(new CustomEvent("udl:chat-pick", { detail: { chat: 3 } }));
		window.dispatchEvent(new CustomEvent("udl:chat-pick", { detail: {} }));
		window.dispatchEvent(new CustomEvent("udl:chat-pick", { detail: { chat: "c-8" } }));
		window.dispatchEvent(new StorageEvent("storage", { key: "other", newValue: "x" }));
		window.dispatchEvent(new StorageEvent("storage", { key: "udl.orch.chat", newValue: null }));
		window.dispatchEvent(new StorageEvent("storage", { key: "udl.orch.chat", newValue: "c-9" }));
		stopPick();
		expect(picked).toEqual(["c-8"]);
	});

	it("parses about strings, remembers the open item and the comment chat", () => {
		expect(parseAbout("task:udl:26.1")).toEqual({ kind: "task", label: "26.1", project: "udl" });
		expect(parseAbout("feature:26")).toEqual({ kind: "feature", label: "26", project: "" });
		expect(parseAbout("question:a:b:c")).toEqual({ kind: "question", label: "c", project: "a:b" });
		expect(parseAbout("action:udl:1")).toBeNull();
		expect(parseAbout("task:udl:")).toBeNull();
		expect(parseAbout("task:")).toBeNull();
		expect(aboutItem(null)).toBe("");
		expect(aboutItem({ item: 5 })).toBe("");
		expect(aboutItem({ item: "task:udl:1" })).toBe("task:udl:1");

		setCurrentAbout("task:udl:1");
		const { result } = renderHook(() => useCurrentAbout());
		expect(result.current).toBe("task:udl:1");
		act(() => setCurrentAbout("task:udl:1"));
		act(() => setCurrentAbout("task:udl:2"));
		expect(result.current).toBe("task:udl:2");
		act(() => setCurrentAbout(null));
		expect(result.current).toBeNull();

		localStorage.clear();
		rememberCommentChat("task:udl:1", "c-5");
		expect(localStorage.getItem("udl-comments-chat:task:udl:1")).toBe("c-5");
		expect(isWindowPath()).toBe(false);
		window.history.pushState({}, "", "/ui/panel/orch/chat");
		expect(isWindowPath()).toBe(true);
		window.history.pushState({}, "", "/");
	});

	it("survives a storage that refuses every read and write", () => {
		const refusing = {
			getItem: () => {
				throw new Error("denied");
			},
			setItem: () => {
				throw new Error("denied");
			},
			removeItem: () => {
				throw new Error("denied");
			},
		} as unknown as Storage;
		vi.stubGlobal("localStorage", refusing);
		try {
			expect(readDraft("task:udl:1")).toBeNull();
			writeDraft("task:udl:1", { text: "x", kind: "progress", reply_to: null, mentions: [] });
			expect(readPlace("c-1")).toBeNull();
			setPlace("c-1", "box");
			clearPlace("c-1");
			expect(readReturn()).toBeNull();
			sendReturn("c-1");
			rememberCommentChat("task:udl:1", "c-1");
			rememberPanelChat("c-1");
			showInPanel("c-1");
		} finally {
			vi.unstubAllGlobals();
		}
	});

	it("names an item for a message as task 26.1", () => {
		expect(aboutLabel("task:udl:26.1")).toBe("task 26.1");
		expect(aboutLabel("held-first")).toBe("held-first");
	});

	it("survives a browser with no local storage", () => {
		vi.stubGlobal("localStorage", undefined);
		try {
			expect(readDraft("task:udl:1")).toBeNull();
			writeDraft("task:udl:1", { text: "x", kind: "progress", reply_to: null, mentions: [] });
			expect(readPlace("c-1")).toBeNull();
			setPlace("c-1", "box");
			clearPlace("c-1");
			expect(readReturn()).toBeNull();
			sendReturn("c-1");
			rememberCommentChat("task:udl:1", "c-1");
			showInPanel("c-1");
			const stopDraft = subscribeDraft("task:udl:1", () => {});
			const stopPlace = subscribePlace("c-1", () => {});
			const stopReturn = subscribeReturn("c-1", () => {});
			const stopPick = subscribePick(() => {});
			stopDraft();
			stopPlace();
			stopReturn();
			stopPick();
		} finally {
			vi.unstubAllGlobals();
		}
	});
});
