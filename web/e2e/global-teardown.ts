import { rm } from "node:fs/promises";

/** Remove the fake GitHub files this run wrote, so no other account or run meets them. */
export default async function globalTeardown(): Promise<void> {
	for (const file of [process.env.UDL_E2E_GITHUB, process.env.UDL_E2E_HUB_GITHUB]) {
		if (file !== undefined && file !== "") {
			await rm(file, { force: true });
		}
	}
}
