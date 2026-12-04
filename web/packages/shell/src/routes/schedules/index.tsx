/**
 * The schedules page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/schedules/")({
	component: () => (
		<AreaSection
			title="Schedules"
			task="20.4"
			note="The scheduler's jobs, and running one now — what works here now is below."
			operations={["list_schedules", "get_schedule", "set_schedule", "run_schedule"]}
		/>
	),
});
