/**
 * The subscriptions page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/subscriptions/")({
	component: () => (
		<AreaSection
			title="Subscriptions"
			task="20.2"
			note="The subscriptions a site's events feed — what works here now is below."
			operations={["list_subscriptions", "get_subscription", "test_subscription"]}
		/>
	),
});
