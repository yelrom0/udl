import { renderSVG } from "uqr";

export function QrCode({ text, label }: { text: string; label: string }) {
	const svg = renderSVG(text, { border: 2, ecc: "M" });
	return (
		<div
			className="inline-block rounded-box bg-base-100 p-2"
			// (The SVG is generated from a string udl gave us, never from HTML.)
			dangerouslySetInnerHTML={{ __html: svg }}
			role="img"
			aria-label={label}
		/>
	);
}
