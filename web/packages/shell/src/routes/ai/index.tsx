/**
 * The ai page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/ai/")({
	component: () => (
		<AreaSection
			title="AI"
			task="20.5"
			note="The local model's answers, and the pages that ask it — what works here now is below."
			operations={["list_ai_providers", "list_ai_models", "set_ai_provider"]}
		/>
	),
});
