/**
 * The runs page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/runs/")({
	component: () => (
		<AreaSection
			title="Runs"
			task="20.3"
			note="A run's steps, their state and their output — what works here now is below."
			operations={["list_runs", "get_run", "cancel_run"]}
		/>
	),
});
