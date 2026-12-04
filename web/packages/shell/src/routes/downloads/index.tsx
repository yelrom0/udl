/**
 * The downloads page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/downloads/")({
	component: () => (
		<AreaSection
			title="Downloads"
			task="19.2"
			note="The download list, its filters and its live progress — what works here now is below."
			operations={["download", "get_download", "list_downloads", "cancel_download"]}
		/>
	),
});
