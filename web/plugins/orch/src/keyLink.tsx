import { projectQuery } from "./stores/project";
import { workspaceHref } from "./workspace";

/** What `<KeyLink>` is given: what kind of key it is, and the key. */
export interface KeyLinkProps {
	/** What the key names: a task, a feature, a question or a to-do (the pages the plugin draws). */
	readonly kind: "task" | "feature" | "question" | "action";
	readonly label: string;
	/** What it is called, when the page knows: drawn after the key, as the rest of the same link
	 * (29.13), so a reader can follow a title as well as a key. */
	readonly title?: string | undefined;
	/** The project to open the page in, when the page has one. */
	readonly project?: string | undefined;
}

/** The page a key of each kind is drawn at. */
const PAGES: Readonly<Record<KeyLinkProps["kind"], string>> = {
	task: "tasks",
	feature: "features",
	question: "questions",
	action: "actions",
};

/**
 * A key, as a link to its own page (29.5): `29.2` is a task's, `29` a feature's, `Q-8` a
 * question's, `A-1` a to-do's — mono, as every key is (Q-8), so a page that names another page
 * can be followed. With a title it is one link, the key then what it is called (29.13); without
 * one (a page that does not know it, or a row with no room) it is the key alone. A to-do has no
 * page of its own: it is a row on the To action page, reached by its key's anchor (45.20).
 */
export function KeyLink({ kind, label, title, project }: KeyLinkProps) {
	// (Its title as text, when the page knows one; a key alone is the key alone, as it was.)
	const titled = title !== undefined && title !== "" ? title : null;
	const page = PAGES[kind];
	const encoded = encodeURIComponent(label);
	const path =
		kind === "action"
			? workspaceHref(`/ui/p/orch/${page}`)
			: workspaceHref(`/ui/p/orch/${page}/${encoded}`);
	const query = project !== undefined ? projectQuery(project) : "";
	const hash = kind === "action" ? `#${encoded}` : "";
	const href = `${path}${query}${hash}`;
	return (
		<a className="link link-hover" href={href}>
			<span className="font-mono">{label}</span>
			{titled !== null ? ` ${titled}` : null}
		</a>
	);
}
