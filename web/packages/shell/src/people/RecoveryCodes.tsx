import { useState } from "react";

export function RecoveryCodes({ codes, onDone }: { codes: readonly string[]; onDone: () => void }) {
	const text = codes.join("\n");
	const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

	const copy = () => {
		if (typeof navigator === "undefined" || !navigator.clipboard?.writeText) {
			setCopyState("failed");
			return;
		}
		void navigator.clipboard
			.writeText(text)
			.then(() => setCopyState("copied"))
			.catch(() => setCopyState("failed"));
	};

	const download = () => {
		const blob = new Blob([`${text}\n`], { type: "text/plain" });
		const url = URL.createObjectURL(blob);
		const link = document.createElement("a");
		link.href = url;
		link.download = "udl-recovery-codes.txt";
		link.click();
		URL.revokeObjectURL(url);
	};

	return (
		<div className="card border border-warning bg-base-100">
			<div className="card-body gap-3">
				<h3 className="card-title text-lg">Your recovery codes</h3>
				<p className="text-sm opacity-80">
					Write these codes down and keep them somewhere safe. Each one signs you in once if you
					lose your password or authenticator. They are shown only this once.
				</p>
				<ul
					className="grid grid-cols-1 gap-1 font-mono text-sm sm:grid-cols-2"
					aria-label="Recovery codes"
				>
					{codes.map((code) => (
						<li key={code} className="rounded-box bg-base-200 px-2 py-1">
							{code}
						</li>
					))}
				</ul>
				{copyState === "failed" ? (
					<p role="alert" className="text-sm text-error">
						Could not copy. Select the codes and copy them by hand.
					</p>
				) : null}
				<div className="card-actions flex-wrap justify-end">
					<button type="button" className="btn btn-outline btn-sm" onClick={copy}>
						{copyState === "copied" ? "Copied" : "Copy"}
					</button>
					<button type="button" className="btn btn-outline btn-sm" onClick={download}>
						Download
					</button>
					<button type="button" className="btn btn-primary" onClick={onDone}>
						I've saved my recovery codes
					</button>
				</div>
			</div>
		</div>
	);
}
