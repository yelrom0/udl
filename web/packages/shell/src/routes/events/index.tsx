/**
 * The events page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/events/")({
	component: () => (
		<AreaSection
			title="Events"
			task="20.1"
			note="The event log, filtered by kind and site — what works here now is below."
			operations={["list_events", "get_event", "list_event_types", "replay_event"]}
		/>
	),
});
