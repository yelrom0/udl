import { afterEach, describe, expect, it } from "vitest";
import { scopedKey, workspaceFromLocation, workspaceHref } from "./workspace";

afterEach(() => {
	window.history.replaceState({}, "", "/");
});

describe("a plugin's browser keys", () => {
	it("keeps the plain key for the default workspace and scopes others", () => {
		expect(scopedKey("udl.orch.folded")).toBe("udl.orch.folded");
		window.history.replaceState({}, "", "/ui/w/acme/tasks");
		expect(workspaceFromLocation()).toBe("acme");
		expect(scopedKey("udl.orch.folded")).toBe("udl.orch.folded:acme");
		window.history.replaceState({}, "", "/ui/w/default/tasks");
		expect(scopedKey("udl.orch.folded")).toBe("udl.orch.folded");
	});

	it("keeps the workspace in every link, default too; a page without one keeps plain links", () => {
		window.history.replaceState({}, "", "/ui/w/default/p/orch/board");
		expect(workspaceHref("/ui/p/orch/tasks/1.1")).toBe("/ui/w/default/p/orch/tasks/1.1");
		window.history.replaceState({}, "", "/ui/w/acme/p/orch/board");
		expect(workspaceHref("/ui/p/orch/tasks/1.1")).toBe("/ui/w/acme/p/orch/tasks/1.1");
		window.history.replaceState({}, "", "/ui/p/orch/board");
		expect(workspaceHref("/ui/p/orch/tasks/1.1")).toBe("/ui/p/orch/tasks/1.1");
	});
});
