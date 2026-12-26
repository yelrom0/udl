/**
 * What every test of this plugin's pages needs: each test's page is its own. A test that renders
 * takes its page away again, so the next one queries a document it alone drew (the shell's own
 * `test-setup.ts` does the same, and jsdom has no `matchMedia` or `EventSource` of its own —
 * this plugin's pages use neither).
 */

import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";
import { clearKept } from "./stores/kept";

// (A wait that gives up after one second fails on a busy machine; five lets a real fault fail.)
configure({ asyncUtilTimeout: 5000 });

afterEach(() => {
	cleanup();
	clearKept();
});
