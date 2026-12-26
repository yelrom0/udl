import { createFileRoute } from "@tanstack/react-router";
import { AnotherDevicePage } from "../people/anotherDevice";

export const Route = createFileRoute("/another-device")({
	component: AnotherDevicePage,
});
