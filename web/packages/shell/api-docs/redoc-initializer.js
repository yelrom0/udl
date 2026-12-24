import { init } from "/api-docs/redoc.standalone.js";

init(
	"/openapi.json",
	{
		disableTelemetry: true,
	},
	document.getElementById("redoc"),
);
