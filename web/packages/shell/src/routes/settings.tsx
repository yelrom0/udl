/**
 * The settings page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../components/AreaSection";
import { AuditSettings } from "../people/AuditSettings";

export const Route = createFileRoute("/settings")({
	component: () => (
		<>
			<AreaSection
				title="Settings"
				task="19.5"
				note="udl's own config, as the server reads it — what works here now is below."
				operations={["get_config", "list_plugins", "get_plugin_settings"]}
			/>
			<AuditSettings />
		</>
	),
});
