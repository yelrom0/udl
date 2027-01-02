/**
 * A pop-out for a header icon (45.17, 45.28, 45.46): one component for the plugin's icons and the
 * shell's own, so the long-text fixes hold for all. Opening one closes the others; Escape and a
 * click outside close it and give the focus back to its button.
 *
 * The shell and each plugin have their own copy of this module, so a copy says on the document
 * which pop-out it opened, and the other copies close theirs.
 */

import {
	type MouseEvent,
	type KeyboardEvent as ReactKeyboardEvent,
	type ReactNode,
	useEffect,
	useRef,
	useSyncExternalStore,
} from "react";

/** What a copy of this module says on the document when one of its pop-outs opens. */
const OPENED = "udl:header-popout";

let openId: string | null = null;
const listeners = new Set<() => void>();

function tell(next: string | null): void {
	openId = next;
	for (const listener of [...listeners]) {
		listener();
	}
}

function setOpen(next: string | null): void {
	if (next !== null) {
		document.dispatchEvent(new CustomEvent(OPENED));
	}
	tell(next);
}

/** Another pop-out is about to open (this copy's own says so too, just before it opens). */
function onOpened(): void {
	if (openId !== null) {
		tell(null);
	}
}

function subscribe(listener: () => void): () => void {
	if (listeners.size === 0) {
		document.addEventListener(OPENED, onOpened);
	}
	listeners.add(listener);
	return () => {
		listeners.delete(listener);
		if (listeners.size === 0) {
			document.removeEventListener(OPENED, onOpened);
		}
	};
}

function snapshot(): string | null {
	return openId;
}

export interface HeaderPopoutProps {
	/** Which pop-out this is; only one stands open at a time. */
	readonly id: string;
	/** The button's name and tooltip, with the count in words. */
	readonly label: string;
	/** The panel's name. */
	readonly panelLabel: string;
	/** The number shown at the icon's corner; 0 shows none, above 99 shows `99+`. */
	readonly badge: number;
	/** The number's colour: red for what waits on the person, yellow for what they should know. */
	readonly tone?: "error" | "warning";
	readonly icon: ReactNode;
	/** Called each time it opens. */
	readonly onOpen?: () => void;
	readonly children: ReactNode;
}

export function HeaderPopout({
	id,
	label,
	panelLabel,
	badge,
	tone = "error",
	icon,
	onOpen,
	children,
}: HeaderPopoutProps) {
	const open = useSyncExternalStore(subscribe, snapshot, snapshot) === id;
	const root = useRef<HTMLDivElement>(null);
	const button = useRef<HTMLButtonElement>(null);

	useEffect(() => {
		if (!open) {
			return;
		}
		const onKey = (event: KeyboardEvent): void => {
			if (event.key !== "Escape") {
				return;
			}
			event.preventDefault();
			setOpen(null);
			button.current?.focus();
		};
		const onDown = (event: Event): void => {
			const path = typeof event.composedPath === "function" ? event.composedPath() : [];
			if (
				root.current !== null &&
				(path.includes(root.current) ||
					(event.target instanceof Node && root.current.contains(event.target)))
			) {
				return;
			}
			setOpen(null);
			button.current?.focus();
		};
		document.addEventListener("keydown", onKey);
		document.addEventListener("mousedown", onDown);
		return () => {
			document.removeEventListener("keydown", onKey);
			document.removeEventListener("mousedown", onDown);
		};
	}, [open]);

	useEffect(
		() => () => {
			if (openId === id) {
				setOpen(null);
			}
		},
		[id],
	);

	const onPanelClick = (event: MouseEvent<HTMLDivElement>): void => {
		const target = event.target;
		if (target instanceof Element && target.closest("a") !== null) {
			setOpen(null);
		}
	};
	const onPanelKeyDown = (event: ReactKeyboardEvent<HTMLDivElement>): void => {
		const target = event.target;
		if (event.key === "Enter" && target instanceof Element && target.closest("a") !== null) {
			setOpen(null);
		}
	};

	const press = (): void => {
		if (open) {
			setOpen(null);
			return;
		}
		setOpen(id);
		onOpen?.();
	};

	const shown = badge > 99 ? "99+" : String(badge);
	return (
		<div ref={root} className="relative inline-flex">
			<button
				ref={button}
				type="button"
				className="btn btn-sm btn-ghost btn-square relative max-[359px]:w-7"
				aria-label={label}
				title={label}
				aria-haspopup="dialog"
				aria-expanded={open}
				onClick={press}
			>
				{icon}
				{badge > 0 && (
					<span
						aria-hidden="true"
						className={`badge badge-xs ${tone === "error" ? "badge-error" : "badge-warning"} absolute top-0 right-0 px-1 leading-none`}
					>
						{shown}
					</span>
				)}
			</button>
			{open && (
				<div
					role="dialog"
					aria-label={panelLabel}
					onClick={onPanelClick}
					onKeyDown={onPanelKeyDown}
					className="rounded-box bg-base-200 absolute top-full right-0 z-30 mt-2 flex max-h-[70vh] w-80 max-w-[calc(100vw-1rem)] flex-col overflow-x-hidden overflow-y-auto p-2 whitespace-normal shadow max-sm:fixed max-sm:inset-x-2 max-sm:top-14 max-sm:mt-0 max-sm:w-auto"
				>
					{children}
				</div>
			)}
		</div>
	);
}
