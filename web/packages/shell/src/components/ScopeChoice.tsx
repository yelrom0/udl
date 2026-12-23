/** Choosing a program's permissions: read only or read and write, never two loose checkboxes. */

import { scopeLabel } from "../people/oauth";

export function ScopeChoice({
	scopes,
	chosen,
	onChange,
	name,
}: {
	scopes: readonly string[];
	chosen: readonly string[];
	onChange: (next: string[]) => void;
	name: string;
}) {
	const both = scopes.includes("read") && scopes.includes("write");
	if (both) {
		const readOnly = chosen.length === 1 && chosen[0] === "read";
		return (
			<fieldset className="mt-3">
				<legend className="label">Permissions</legend>
				<div className="flex flex-wrap gap-4">
					<label className="flex items-center gap-2 text-sm">
						<input
							type="radio"
							name={name}
							className="radio radio-sm"
							checked={readOnly}
							onChange={() => onChange(["read"])}
						/>
						Read
					</label>
					<label className="flex items-center gap-2 text-sm">
						<input
							type="radio"
							name={name}
							className="radio radio-sm"
							checked={!readOnly}
							onChange={() => onChange([...scopes])}
						/>
						Read and change
					</label>
				</div>
			</fieldset>
		);
	}
	return (
		<fieldset className="mt-3">
			<legend className="label">Permissions</legend>
			<div className="flex flex-wrap gap-4">
				{scopes.map((scope) => (
					<label key={scope} className="flex items-center gap-2 text-sm">
						<input
							type="checkbox"
							className="checkbox checkbox-sm"
							checked={chosen.includes(scope)}
							onChange={() =>
								onChange(
									chosen.includes(scope)
										? chosen.filter((item) => item !== scope)
										: [...chosen, scope],
								)
							}
						/>
						{scopeLabel(scope)}
					</label>
				))}
			</div>
		</fieldset>
	);
}
