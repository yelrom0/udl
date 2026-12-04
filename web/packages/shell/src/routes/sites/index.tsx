/**
 * The sites page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/sites/")({
	component: () => (
		<AreaSection
			title="Sites"
			task="19.3"
			note="The site list and the per-site pages — what works here now is below."
			operations={["list_sites", "get_site", "probe_url"]}
		/>
	),
});
