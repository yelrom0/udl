/** udl's shared UI: one place for the components the shell, the orchestrator and generated pages draw. */

export { Breadcrumbs, type Crumb } from "./Breadcrumbs";
export { ConfirmDialog, type ConfirmDialogProps } from "./ConfirmDialog";
export { describe, ErrorCard, type ErrorCardProps } from "./ErrorCard";
export { HeaderPopout, type HeaderPopoutProps } from "./HeaderPopout";
export { Icon } from "./Icon";
export { Placeholder, type PlaceholderProps } from "./Placeholder";
export { Popout, type PopoutProps } from "./Popout";
export {
	fieldOf,
	TextBox,
	type TextBoxHandle,
	type TextBoxKey,
	type TextBoxProps,
} from "./TextBox";
export { relative, TICK, TimeAgo, type TimeAgoProps } from "./TimeAgo";
export { hasKeyboard, setTyping, type Typing, typingOf, useTyping } from "./typing";
