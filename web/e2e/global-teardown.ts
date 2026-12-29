import { rm } from "node:fs/promises";

/** Remove the fake GitHub files this run wrote, so no other account or run meets them. */
export default async function globalTeardown(): Promise<void> {
	for (const file of [process.env.UDL_E2E_GITHUB, process.env.UDL_E2E_HUB_GITHUB]) {
		if (file !== undefined && file !== "") {
			await rm(file, { force: true });
		}
	}
	const port = process.env.UDL_E2E_PORT;
	if (port === undefined) return;
	const answer = await fetch(`http://127.0.0.1:${port}/plugins/orch/list_projects`, {
		method: "POST",
		headers: { "Content-Type": "application/json", "X-API-Key": "e2e-key" },
		body: "{}",
	});
	if (!answer.ok) return;
	const body = (await answer.json()) as { projects?: { name?: string }[] };
	const left = (body.projects ?? [])
		.map((one) => one.name ?? "")
		.filter((name) => name !== "" && name !== "udl");
	if (left.length > 0) {
		throw new Error(`left behind: ${left.join(", ")}`);
	}
}
