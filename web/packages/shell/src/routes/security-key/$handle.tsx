/**
 * A hub admin's page to set up a security key for one person (57.9): `/security-key/<handle>`.
 */

import { createFileRoute } from "@tanstack/react-router";
import { PasskeySetup } from "../../people/PasskeySetup";

export const Route = createFileRoute("/security-key/$handle")({
	component: SecurityKeyPage,
});

function SecurityKeyPage() {
	const { handle } = Route.useParams();
	return <PasskeySetup handle={handle} />;
}
