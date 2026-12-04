/**
 * The databases page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../components/AreaSection";

export const Route = createFileRoute("/databases")({
	component: () => (
		<AreaSection
			title="Databases"
			task="19.5"
			note="The database connections, their migrations and their settings — what works here now is below."
			operations={["list_databases", "sync_databases"]}
		/>
	),
});
