import { describe, expect, it } from "vitest";
import {
	agentCrumbs,
	at,
	featureCrumbs,
	pageCrumbs,
	projectPage,
	questionCrumbs,
	taskCrumbs,
	trail,
} from "./crumbs";
import type { Crumb } from "./page";

/** A page's crumbs as they read: each one's label, and its href when it is a link. */
function said(crumbs: readonly Crumb[]) {
	return crumbs.map((crumb) => [crumb.label, crumb.href ?? null]);
}

describe("a page's crumbs", () => {
	it("is the home alone on the home page, and not a link to itself", () => {
		expect(said(trail())).toEqual([["Inbox", null]]);
	});

	it("is the home, then the page, on a page of the home's own", () => {
		expect(said(pageCrumbs("Board"))).toEqual([
			["Inbox", at("inbox")],
			["Board", null],
		]);
	});

	it("goes home, then the project, then a feature, then a task", () => {
		expect(
			said(
				taskCrumbs("29.13", "Titles as links", {
					key: "29",
					title: "Screens and the plugin",
					project: "udl",
				}),
			),
		).toEqual([
			["Inbox", at("inbox")],
			["udl", projectPage("udl")],
			["Feature 29 Screens and the plugin", at("features/29")],
			["Task 29.13 Titles as links", null],
		]);
	});

	it("keeps a task whose feature udl did not say yet one crumb short", () => {
		expect(said(taskCrumbs("29.13", null, null))).toEqual([
			["Inbox", at("inbox")],
			["Task 29.13", null],
		]);
	});

	it("goes home, then the project, then the feature", () => {
		expect(said(featureCrumbs("29", { title: "Screens and the plugin", project: "udl" }))).toEqual([
			["Inbox", at("inbox")],
			["udl", projectPage("udl")],
			["Feature 29 Screens and the plugin", null],
		]);
	});

	it("goes home, then Q&A, then the question with its title", () => {
		expect(said(questionCrumbs("Q-8", "Screens"))).toEqual([
			["Inbox", at("inbox")],
			["Q&A", at("questions")],
			["Q-8 Screens", null],
		]);
	});

	it('says "Agent" for a page opened before it has read the agent', () => {
		expect(said(agentCrumbs(""))).toEqual([
			["Inbox", at("inbox")],
			["Agents", at("agents")],
			["Agent", null],
		]);
	});

	it("goes home, then the agents, then the agent", () => {
		expect(said(agentCrumbs("deepseek-a"))).toEqual([
			["Inbox", at("inbox")],
			["Agents", at("agents")],
			["deepseek-a", null],
		]);
	});

	it("keeps a key with a slash in it whole in a feature's link", () => {
		expect(said(featureCrumbs("a/b", null))).toEqual([
			["Inbox", at("inbox")],
			["Feature a/b", null],
		]);
		expect(
			said(
				taskCrumbs("29.13", "A task", { key: "a/b", title: "A feature", project: "udl" }),
			)[2]?.[1],
		).toBe(at("features/a%2Fb"));
	});
});
