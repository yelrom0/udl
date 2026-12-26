import { mkdirSync } from "node:fs";
import { expect, type Page, test } from "@playwright/test";
import { gotoWorkspace, SIGNED_IN } from "./helpers";

/**
 * 45.31: the shared components' styles are in both style sheets — the shell's own DOM and an
 * orchestrator page's shadow root — so each component is drawn and pictured in both places.
 */

const SHOTS = process.env.UDL_E2E_SHOTS ?? "/tmp/opencode";

type Kind = "shell" | "orch";

interface Component {
	readonly name: string;
	readonly markup: string;
	readonly checks: readonly {
		readonly selector: string;
		readonly property: string;
		readonly expected: string;
	}[];
}

const COMPONENTS: readonly Component[] = [
	{
		name: "confirm-dialog",
		markup: `
			<dialog class="modal" open aria-labelledby="shared-confirm-title">
				<div class="modal-box">
					<h3 id="shared-confirm-title" class="text-lg font-bold">Are you sure?</h3>
					<p class="py-4">Delete the site?</p>
					<div class="modal-action">
						<button type="button" class="btn">Cancel</button>
						<button type="button" class="btn btn-error">Delete</button>
					</div>
				</div>
			</dialog>`,
		checks: [
			{ selector: "dialog.modal", property: "display", expected: "grid" },
			{ selector: ".modal-box", property: "padding-top", expected: "24px" },
		],
	},
	{
		name: "popout",
		markup: `<button type="button" class="btn btn-ghost btn-xs" title="Pop out" aria-label="Pop out">Pop out</button>`,
		checks: [
			{ selector: "button", property: "display", expected: "inline-flex" },
			{ selector: "button", property: "border-radius", expected: "4px" },
		],
	},
	{
		name: "placeholder",
		markup: `
			<section class="my-6">
				<h1 class="text-2xl font-bold">Coming soon</h1>
				<p class="mt-2 opacity-70">This page will do the thing.</p>
			</section>`,
		checks: [
			{ selector: "section", property: "margin-top", expected: "24px" },
			{ selector: "h1", property: "font-weight", expected: "700" },
		],
	},
	{
		name: "error-card",
		markup: `
			<div role="alert" class="alert alert-error my-4">
				<div>
					<p class="font-semibold">Something went wrong</p>
					<p class="text-sm">A hint about what to do.</p>
					<button type="button" class="btn btn-sm mt-2">Try again</button>
				</div>
			</div>`,
		checks: [
			{ selector: "[role=alert]", property: "margin-top", expected: "16px" },
			{ selector: ".font-semibold", property: "font-weight", expected: "600" },
		],
	},
];

async function call(page: Page, name: string, body: object): Promise<unknown> {
	const answer = await page.request.post(`/plugins/orch/${name}`, {
		headers: { "X-UDL-CSRF": "1", Origin: new URL(page.url()).origin },
		data: body,
	});
	expect(answer.ok(), `${name} answered ${answer.status()}: ${await answer.text()}`).toBe(true);
	return await answer.json();
}

async function mount(page: Page, kind: Kind, markup: string): Promise<void> {
	await page.evaluate(
		({ kind, markup }) => {
			document.querySelector("#shared-check")?.remove();
			const host = document.querySelector(".udl-plugin-slot");
			const target = host?.shadowRoot?.querySelector(".udl-plugin-content");
			target?.querySelector("#shared-check")?.remove();
			const box = document.createElement("div");
			box.id = "shared-check";
			box.innerHTML = markup;
			if (kind === "shell") {
				document.body.append(box);
				return;
			}
			if (target === null || target === undefined) {
				throw new Error("the orchestrator page has no shadow root");
			}
			target.append(box);
		},
		{ kind, markup },
	);
}

async function measure(
	page: Page,
	kind: Kind,
	selector: string,
	property: string,
): Promise<string> {
	return page.evaluate(
		({ kind, selector, property }) => {
			const host = document.querySelector(".udl-plugin-slot");
			const scope: ParentNode = kind === "shell" ? document : (host?.shadowRoot ?? document);
			const element = scope.querySelector(`#shared-check ${selector}`);
			if (element === null) {
				throw new Error(`missing ${selector}`);
			}
			return getComputedStyle(element).getPropertyValue(property);
		},
		{ kind, selector, property },
	);
}

async function picture(
	page: Page,
	testInfo: { readonly project: { readonly name: string } },
	name: string,
): Promise<void> {
	mkdirSync(SHOTS, { recursive: true });
	await page.screenshot({
		path: `${SHOTS}/45.31-${testInfo.project.name}-shared-${name}.png`,
		fullPage: false,
	});
}

async function waitForOrch(page: Page): Promise<void> {
	await expect
		.poll(
			async () =>
				page
					.locator(".udl-plugin-slot")
					.first()
					.evaluate((host) => {
						return host.shadowRoot?.querySelector(".udl-plugin-content") !== null;
					}),
			{ timeout: 15_000 },
		)
		.toBe(true);
}

test.use({ storageState: SIGNED_IN });

test("shared components draw on a shell page and on an orchestrator page (45.31)", async ({
	page,
}, testInfo) => {
	await gotoWorkspace(page, "/ui/");
	await call(page, "set_project", { name: "udl", title: "udl" });

	for (const kind of ["shell", "orch"] as const) {
		if (kind === "shell") {
			await gotoWorkspace(page, "/ui/settings");
		} else {
			await gotoWorkspace(page, "/ui/p/orch/inbox?project=udl");
			await waitForOrch(page);
		}
		for (const component of COMPONENTS) {
			await mount(page, kind, component.markup);
			for (const check of component.checks) {
				expect(
					await measure(page, kind, check.selector, check.property),
					`${component.name} ${check.selector} ${check.property} on ${kind}`,
				).toBe(check.expected);
			}
			await picture(page, testInfo, `${component.name}-${kind}`);
		}
	}
});
