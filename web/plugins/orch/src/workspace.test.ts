import { afterEach, describe, expect, it } from "vitest";
import { scopedKey, workspaceFromLocation } from "./workspace";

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
});
