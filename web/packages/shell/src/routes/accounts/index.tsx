/**
 * The accounts page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/accounts/")({
	component: () => (
		<AreaSection
			title="Accounts"
			task="20.6"
			note="Signing udl in to Gmail, Slack and the other integrations — what works here now is below."
			operations={["list_accounts", "get_account", "set_account", "check_account"]}
		/>
	),
});
