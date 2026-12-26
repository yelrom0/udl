// Redoc renders its own Redocly logo image from cdn.redoc.ly with no option to turn it off.
// Its src is dropped before the browser sees it, so the page makes no request off udl's origin.
const source = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, "src");
if (source?.set) {
	Object.defineProperty(HTMLImageElement.prototype, "src", {
		...source,
		set(value) {
			if (typeof value === "string" && value.startsWith("https://cdn.redoc.ly/")) return;
			source.set?.call(this, value);
		},
	});
}
const setAttribute = Element.prototype.setAttribute;
Element.prototype.setAttribute = function (name, value) {
	if (
		this instanceof HTMLImageElement &&
		String(name).toLowerCase() === "src" &&
		typeof value === "string" &&
		value.startsWith("https://cdn.redoc.ly/")
	)
		return;
	setAttribute.call(this, name, value);
};
const { init } = await import("/api-docs/redoc.standalone.js");

const fontFamily =
	getComputedStyle(document.documentElement).getPropertyValue("--font-sans").trim() ||
	getComputedStyle(document.body).fontFamily;

init(
	"/openapi.json",
	{
		disableTelemetry: true,
		theme: {
			typography: {
				fontFamily,
				code: {
					fontFamily: "ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace",
				},
			},
		},
	},
	document.getElementById("redoc"),
);
