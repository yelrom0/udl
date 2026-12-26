import { madeByOf } from "../model";
import { workspaceHref } from "../workspace";

/** Who made an agent: the name without its kind's prefix, linked when it is an agent. */
export function MadeBy({ value }: { readonly value: string }) {
	const made = madeByOf(value);
	if (made.kind === "agent") {
		return (
			<span className="text-xs opacity-60">
				{"made by "}
				<a
					className="link link-hover"
					href={workspaceHref(`/ui/p/orch/agents/${encodeURIComponent(made.name)}`)}
				>
					{made.name}
				</a>
			</span>
		);
	}
	return <span className="text-xs opacity-60">{`made by ${made.name}`}</span>;
}
