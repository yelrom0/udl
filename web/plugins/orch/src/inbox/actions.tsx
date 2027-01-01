import { KeyLink } from "../keyLink";
import { Markdown } from "../markdown";
import type { Action } from "../model";
import { workspaceHref } from "../workspace";
import { Card } from "./cards";

/** The three groups an action can be in (28.2), in the order a person reads them. */
const GROUPS: readonly { readonly when: string; readonly title: string }[] = [
	{ when: "now", title: "Now" },
	{ when: "after", title: "After" },
	{ when: "later", title: "Later" },
];

/** One thing only a person can do: its key, what it is, and what it waits on. */
function Row({ action, project }: { readonly action: Action; readonly project: string }) {
	return (
		<li className="flex flex-wrap items-center gap-2 border-base-content/10 border-b py-2 text-sm last:border-b-0">
			<span className="flex min-w-0 flex-1 flex-col gap-1">
				{action.agent !== null ? (
					<a
						className="link link-hover"
						href={workspaceHref(`/ui/p/orch/agents/${encodeURIComponent(action.agent)}`)}
					>
						{action.title}
					</a>
				) : (
					<KeyLink kind="action" label={action.key} project={project} title={action.title} />
				)}
				{action.text !== "" && <Markdown compact lines={3} text={action.text} />}
			</span>
			{action.after !== null && (
				<span className="flex items-center gap-1 text-xs opacity-70">
					<span>after</span>
					<KeyLink kind="task" label={action.after} project={project} />
				</span>
			)}
			{action.task !== null && <KeyLink kind="task" label={action.task} project={project} />}
		</li>
	);
}

/**
 * What only a person can do (28.2): now, then after, then later — each with what it is and what
 * it waits on. 29.8 gives each its result box and its Done; here they are what the inbox says.
 */
export function ActionsCard({
	actions,
	project,
}: {
	readonly actions: readonly Action[];
	readonly project: string;
}) {
	return (
		<Card count={actions.length} id="actions" page="inbox" title="To action">
			{actions.length === 0 ? (
				<p className="text-sm opacity-70">Nothing needs a person.</p>
			) : (
				GROUPS.map((group) => {
					const mine = actions.filter((one) => one.when === group.when);
					if (mine.length === 0) {
						return null;
					}
					return (
						<div className="flex flex-col gap-1" key={group.when}>
							<h3 className="text-xs font-semibold uppercase tracking-wide opacity-60">
								{group.title}
							</h3>
							<ul className="flex flex-col">
								{mine.map((action) => (
									<Row action={action} key={action.key} project={project} />
								))}
							</ul>
						</div>
					);
				})
			)}
		</Card>
	);
}
