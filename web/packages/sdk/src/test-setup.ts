/**
 * What the component tests need: a page that starts empty. Each test renders its own form, and
 * the one before it is taken away — as the shell's own setup does.
 */

import { cleanup, configure } from "@testing-library/react";
import { afterEach } from "vitest";

// (A wait that gives up after one second fails on a busy machine; five lets a real fault fail.)
configure({ asyncUtilTimeout: 5000 });

afterEach(cleanup);
