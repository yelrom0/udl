/** udl's shared UI: one place for the components the shell, the orchestrator and generated pages draw. */

export { Breadcrumbs, type Crumb } from "./Breadcrumbs";
export { ConfirmDialog, type ConfirmDialogProps } from "./ConfirmDialog";
export { describe, ErrorCard, type ErrorCardProps } from "./ErrorCard";
export { Icon } from "./Icon";
export {
	headingsOf,
	Markdown,
	type MarkdownEntry,
	type MarkdownProps,
	markdownOf,
	slugOf,
	specHeadings,
} from "./markdown";
export { Placeholder, type PlaceholderProps } from "./Placeholder";
export { Popout, type PopoutProps } from "./Popout";
export { relative, TICK, TimeAgo, type TimeAgoProps } from "./TimeAgo";
