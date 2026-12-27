import type { Reporter, TestCase, TestResult } from "@playwright/test/reporter";

const API_KEY = "e2e-key";

/** The projects the e2e udl has in its default workspace. */
async function projects(): Promise<string[]> {
	const port = process.env.UDL_E2E_PORT;
	if (port === undefined) return [];
	const answer = await fetch(`http://127.0.0.1:${port}/plugins/orch/list_projects`, {
		method: "POST",
		headers: { "Content-Type": "application/json", "X-API-Key": API_KEY },
		body: "{}",
	});
	if (!answer.ok) return [];
	const body = (await answer.json()) as { projects?: { name?: string }[] };
	return (body.projects ?? []).map((one) => one.name ?? "").filter((one) => one !== "");
}

/** Every spec starts and ends with the same projects (the shared `udl` one aside). */
export default class ProjectsReporter implements Reporter {
	private readonly before = new Map<string, string[]>();

	async onTestBegin(test: TestCase): Promise<void> {
		this.before.set(test.id, await projects());
	}

	async onTestEnd(test: TestCase, result: TestResult): Promise<void> {
		const before = this.before.get(test.id) ?? [];
		this.before.delete(test.id);
		const after = await projects();
		const left = after.filter((name) => !before.includes(name) && name !== "udl");
		if (left.length === 0) return;
		const message = `left the project ${left.join(", ")} behind`;
		result.status = "failed";
		result.error = { message };
		result.errors = [{ message }];
	}
}
