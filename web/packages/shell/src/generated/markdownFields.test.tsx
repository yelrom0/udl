/**
 * -------------------------
 * - markdownFields.test.tsx -
 * -------------------------
 *
 * 45.31's proof, in the generated pages: every response in the API's `openapi.json` whose
 * schema says a field is `format: markdown` draws that field as formatted text — never its
 * `**`, backticks or table pipes — and never as live HTML when the text is unsafe. The cases
 * come from the schema itself, not from a list written by hand.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { render, waitFor } from "@testing-library/react";
import type { JsonObject, JsonValue } from "@udl/ui-sdk";
import { describe, expect, it } from "vitest";
import { ResultView } from "./ResultView";

const OPENAPI: JsonObject = JSON.parse(readFileSync(join("..", "api", "openapi.json"), "utf8"));

const EVERYTHING = [
	"## Heading",
	"",
	"A paragraph with **bold**, *italic*, `inline` and a [link](https://example.com/x).",
	"",
	"```sh",
	"$ echo hi",
	"```",
	"",
	"| Column | Value |",
	"| --- | --- |",
	"| one | 1 |",
	"",
	"- one",
	"- [x] done",
	"",
	"> quoted",
].join("\n");

const UNSAFE = [
	'<script>alert(1)</script><img src="x" onerror="alert(2)"><p style="color:red">hi</p>',
	"",
	"**safe bold**",
].join("\n");

function objectOf(value: JsonValue | undefined, what: string): JsonObject {
	if (typeof value !== "object" || value === null || Array.isArray(value)) {
		throw new Error(`openapi.json: ${what} is not an object`);
	}
	return value;
}

function propertiesOf(schema: JsonObject): Readonly<Record<string, JsonValue>> {
	const properties = schema.properties;
	if (typeof properties !== "object" || properties === null || Array.isArray(properties)) {
		return {};
	}
	return properties;
}

function resolve(schema: JsonValue): JsonObject {
	let found = objectOf(schema, "a schema");
	for (let step = 0; step < 20; step += 1) {
		const ref = found.$ref;
		if (typeof ref !== "string") {
			return found;
		}
		const name = ref.slice(ref.lastIndexOf("/") + 1);
		const components = objectOf(OPENAPI.components, "components");
		const schemas = objectOf(components.schemas, "schemas");
		found = objectOf(schemas[name], name);
	}
	throw new Error("a $ref chain deeper than 20");
}

function isMarkdown(schema: JsonValue): boolean {
	const found = objectOf(schema, "a property");
	if (found.format === "markdown") {
		return true;
	}
	for (const key of ["anyOf", "oneOf", "allOf"]) {
		const branches = found[key];
		if (Array.isArray(branches) && branches.some((branch) => isMarkdown(branch))) {
			return true;
		}
	}
	return false;
}

/** The record's own markdown fields: what ResultView draws with `<Markdown>` (not JSON). */
function markdownFields(schema: JsonValue): readonly string[] {
	const said = resolve(schema);
	return Object.entries(propertiesOf(said))
		.filter(([, field]) => isMarkdown(field))
		.map(([name]) => name);
}

/** A scalar placeholder for a field that is not markdown: non-scalars stay null so the result
 * keeps its flat description-list or table shape. */
function placeholder(schema: JsonValue): JsonValue {
	const found = resolve(schema);
	for (const key of ["anyOf", "oneOf"]) {
		const branches = found[key];
		if (!Array.isArray(branches)) {
			continue;
		}
		const real = branches.find(
			(branch) =>
				objectOf(branch, "a branch").type !== "null" && objectOf(branch, "a branch").const !== null,
		);
		if (real !== undefined) {
			return placeholder(real);
		}
	}
	if (Array.isArray(found.enum) && found.enum.length > 0) {
		return found.enum[0] ?? null;
	}
	switch (found.type) {
		case "boolean":
			return false;
		case "integer":
		case "number":
			return 1;
		case "string":
			return "x";
		default:
			return null;
	}
}

function record(schema: JsonObject, text: string): JsonValue {
	const value: Record<string, JsonValue> = {};
	for (const [name, field] of Object.entries(propertiesOf(schema))) {
		value[name] = isMarkdown(field) ? text : placeholder(field);
	}
	return value;
}

interface Case {
	readonly label: string;
	readonly schema: JsonValue;
	readonly fields: readonly string[];
	/** The response value, with `text` in each markdown field. */
	readonly value: (text: string) => JsonValue;
}

function casesOf(): readonly Case[] {
	const paths = objectOf(OPENAPI.paths, "paths");
	const found: Case[] = [];
	for (const methods of Object.values(paths)) {
		if (typeof methods !== "object" || methods === null || Array.isArray(methods)) {
			continue;
		}
		for (const operation of Object.values(methods)) {
			if (typeof operation !== "object" || operation === null || Array.isArray(operation)) {
				continue;
			}
			const name = operation.operationId;
			if (typeof name !== "string") {
				continue;
			}
			const responses = operation.responses;
			if (typeof responses !== "object" || responses === null || Array.isArray(responses)) {
				continue;
			}
			const ok = objectOf(responses["200"] ?? {}, `${name} 200`);
			const content = objectOf(ok.content ?? {}, `${name} content`);
			const json = objectOf(content["application/json"] ?? {}, `${name} json`);
			const schema = json.schema ?? {};
			const said = resolve(schema);
			if (said.type === "array") {
				const items = resolve(said.items ?? {});
				const fields = markdownFields(items);
				if (fields.length > 0) {
					found.push({
						label: `${name} (list)`,
						schema,
						fields,
						value: (text) => [record(items, text)],
					});
				}
				continue;
			}
			const direct = markdownFields(said);
			if (direct.length > 0) {
				found.push({
					label: name,
					schema,
					fields: direct,
					value: (text) => record(said, text),
				});
				continue;
			}
			// (A list of records under one key: `list_actions`' `{actions: [...]}`, the table shape.)
			for (const [prop, field] of Object.entries(propertiesOf(said))) {
				const resolved = resolve(field);
				if (resolved.type !== "array") {
					continue;
				}
				const items = resolve(resolved.items ?? {});
				const fields = markdownFields(items);
				if (fields.length === 0) {
					continue;
				}
				found.push({
					label: `${name} (${prop})`,
					schema,
					fields,
					value: (text) => {
						const value: Record<string, JsonValue> = {};
						for (const [other, otherField] of Object.entries(propertiesOf(said))) {
							value[other] = other === prop ? [record(items, text)] : placeholder(otherField);
						}
						return value;
					},
				});
			}
		}
	}
	return found;
}

const CASES = casesOf();

describe("every markdown response in openapi.json (45.31)", () => {
	it("finds the operations whose answer has markdown fields", () => {
		expect(CASES.length).toBeGreaterThan(40);
		expect(CASES.map((one) => one.label)).toContain("orch_get_task (notes)");
		expect(CASES.map((one) => one.label)).toContain("list_ai_providers (providers)");
		expect(CASES.map((one) => one.label)).toContain("set_ai_provider");
	});

	for (const one of CASES) {
		it(`draws ${one.label}'s ${one.fields.join(", ")} as formatted text, never as HTML`, async () => {
			const shown = render(
				<ResultView document={OPENAPI} schema={one.schema} value={one.value(EVERYTHING)} />,
			);
			await waitFor(() => {
				expect(shown.container.querySelector("strong")?.textContent).toBe("bold");
			});
			const markdown = shown.container.querySelector(".udl-md");
			expect(markdown).not.toBeNull();
			expect(markdown?.querySelector("h2")?.textContent).toBe("Heading");
			expect(markdown?.querySelector("em")?.textContent).toBe("italic");
			expect(markdown?.querySelector("blockquote")).not.toBeNull();
			expect(markdown?.querySelector("a")?.getAttribute("href")).toBe("https://example.com/x");
			const preview = markdown?.classList.contains("udl-md-lines") === true;
			if (preview) {
				expect(markdown?.querySelector("pre")).toBeNull();
				expect(markdown?.querySelector("table")).toBeNull();
			} else {
				expect(markdown?.querySelector("pre")?.textContent).toContain("echo hi");
				expect(markdown?.querySelector("table")).not.toBeNull();
			}
			const text = shown.container.textContent ?? "";
			expect(text).not.toContain("**");
			expect(text).not.toContain("`");
			expect(text).not.toContain("| --- |");
			expect(text).not.toContain("## Heading");
			expect(text).not.toContain("[link](");
			shown.unmount();

			const unsafe = render(
				<ResultView document={OPENAPI} schema={one.schema} value={one.value(UNSAFE)} />,
			);
			await waitFor(() => {
				expect(unsafe.container.querySelector("strong")?.textContent).toBe("safe bold");
			});
			expect(unsafe.container.querySelector("script")).toBeNull();
			expect(unsafe.container.querySelector("[onerror]")).toBeNull();
			expect(unsafe.container.querySelector("[style*='color:red']")).toBeNull();
			unsafe.unmount();
		});
	}
});
