import { renderSVG } from "uqr";

export function QrCode({ text, label }: { text: string; label: string }) {
	const svg = renderSVG(text, { border: 2, ecc: "M" });
	const src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svg)}`;
	return (
		<div className="inline-block rounded-box bg-base-100 p-2">
			<img src={src} alt={label} className="block" width={200} height={200} />
		</div>
	);
}
