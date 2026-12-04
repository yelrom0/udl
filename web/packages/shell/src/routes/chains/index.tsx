/**
 * The chains page: what works today (24.10) is drawn here — the generated operations for
 * this area — until its own task builds the page.
 */

import { createFileRoute } from "@tanstack/react-router";
import { AreaSection } from "../../components/AreaSection";

export const Route = createFileRoute("/chains/")({
	component: () => (
		<AreaSection
			title="Chains"
			task="19.4"
			note="Building and running a chain of steps — what works here now is below."
			operations={["export_chain", "import_chains", "test_chain"]}
		/>
	),
});
