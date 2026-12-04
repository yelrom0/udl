/**
 * The actions page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/actions/")({
	component: () => (
		<AreaSection
			title="Actions"
			task="20.3"
			note="What a subscription does when it fires — what works here now is below."
			operations={["list_actions", "get_action", "set_action", "run_action"]}
		/>
	),
});
