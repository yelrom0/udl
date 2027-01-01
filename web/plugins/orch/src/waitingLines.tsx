/**
 * What waits on a person, as a list of links (45.17): the header's pop-outs and the pages' card
 * of other projects (45.41) draw the same lines, each into its own workspace and project.
 */

import { chooseProjectIn } from "./stores/project";
import { type WaitingLine, waitingHref } from "./waiting";

/** Under a line: `workspace › project`, or only the project when there is one workspace. */
function where(line: WaitingLine, workspaces: readonly string[]): string {
	if (workspaces.length <= 1) {
		return line.project;
	}
	return line.project === "" ? line.workspace : `${line.workspace} › ${line.project}`;
}

/** The lines: every one stays inside its list, a title takes two lines at most and breaks an
 * unbroken word, and the place below is cut to one line. */
export function WaitingLines({
	lines,
	workspaces,
}: {
	readonly lines: readonly WaitingLine[];
	readonly workspaces: readonly string[];
}) {
	return (
		<ul className="flex w-full min-w-0 flex-col">
			{lines.map((one) => {
				const place = where(one, workspaces);
				return (
					<li key={`${one.workspace}:${one.kind}:${one.project}:${one.key}`} className="min-w-0">
						<a
							href={waitingHref(one)}
							onClick={() => {
								chooseProjectIn(one.workspace, one.project);
							}}
							className="flex min-w-0 max-w-full flex-col gap-0.5 rounded-lg px-2 py-1.5 hover:bg-base-300"
						>
							<span
								className="line-clamp-2 min-w-0 max-w-full text-sm [overflow-wrap:anywhere]"
								title={one.title}
							>
								<span className="font-mono">{one.key}</span> {one.title}
							</span>
							<span className="block min-w-0 max-w-full truncate text-xs opacity-60" title={place}>
								{place}
							</span>
						</a>
					</li>
				);
			})}
		</ul>
	);
}

/** The workspaces whose lines are missing, because they couldn't be read. */
export function Unread({ workspaces }: { readonly workspaces: readonly string[] }) {
	if (workspaces.length === 0) {
		return null;
	}
	return (
		<ul className="flex w-full min-w-0 flex-col">
			{workspaces.map((name) => (
				<li
					className="max-w-full px-2 py-1 text-xs text-error [overflow-wrap:anywhere]"
					key={`failed:${name}`}
				>
					{name} couldn't be read
				</li>
			))}
		</ul>
	);
}
