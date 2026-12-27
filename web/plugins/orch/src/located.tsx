import type { UIContext } from "@udl/ui-sdk";
import type { LocatedMatch } from "./hooks";
import { chooseProject } from "./stores/project";
import { pagePath } from "./workspace";

/** A short choice between the projects a bare key was found in (45.39). */
export function LocatedChoice({
	ctx,
	matches,
	kind,
}: {
	readonly ctx: UIContext;
	readonly matches: readonly LocatedMatch[];
	readonly kind: string;
}) {
	const pick = (project: string): void => {
		chooseProject(project);
		const url = new URL(window.location.href);
		url.searchParams.set("project", project);
		ctx.navigate?.(`${pagePath()}${url.search}${url.hash}`);
	};
	return (
		<section aria-label={`Which project's ${kind}?`} className="flex flex-col gap-2">
			<p className="text-sm opacity-70">{`That ${kind} is in more than one project. Choose one:`}</p>
			<ul className="flex flex-col gap-1">
				{matches.map((one) => (
					<li key={one.project}>
						<button
							type="button"
							className="link link-hover text-left"
							onClick={() => pick(one.project)}
						>
							<span className="font-mono">{one.project}</span>
							{one.title !== "" && one.title !== one.project ? ` — ${one.title}` : null}
						</button>
					</li>
				))}
			</ul>
		</section>
	);
}
