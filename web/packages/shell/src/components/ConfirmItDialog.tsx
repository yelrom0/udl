/**
 * "Confirm it's you": the dialog a guarded account action opens. It offers the ways the
 * account has (password with its second factor, or a passkey), and Cancel returns the focus
 * to the button that started the action. Escape cancels and Tab stays inside the dialog.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import {
	type ConfirmOptions,
	confirmWithPasskey,
	confirmWithPassword,
	getConfirmOptions,
	said,
} from "../people/api";
import { getPasskey } from "../people/webauthn";
import {
	answerConfirmation,
	type ConfirmationQuestion,
	useConfirmation,
} from "../stores/confirmation";

function focusableIn(dialog: HTMLElement): HTMLElement[] {
	return [
		...dialog.querySelectorAll<HTMLElement>(
			'button, [href], input, select, textarea, [tabindex]:not([tabindex="-1"])',
		),
	].filter((element) => !element.hasAttribute("disabled") && element.tabIndex !== -1);
}

function ConfirmItDialog({ question }: { question: ConfirmationQuestion }) {
	const [options, setOptions] = useState<ConfirmOptions | null>(null);
	const [password, setPassword] = useState("");
	const [code, setCode] = useState("");
	const [problem, setProblem] = useState<string | null>(null);
	const [busy, setBusy] = useState(false);
	const firstField = useRef<HTMLInputElement | null>(null);
	const passkeyButton = useRef<HTMLButtonElement | null>(null);
	const dialogRef = useRef<HTMLDialogElement | null>(null);

	const loadOptions = useCallback(() => {
		let live = true;
		setProblem(null);
		void getConfirmOptions()
			.then((found) => {
				if (live) {
					setOptions(found);
				}
			})
			.catch((error: unknown) => {
				if (live) {
					setProblem(said(error));
				}
			});
		return () => {
			live = false;
		};
	}, []);

	useEffect(() => {
		const before = document.activeElement instanceof HTMLElement ? document.activeElement : null;
		const cancelLoading = loadOptions();
		return () => {
			cancelLoading();
			before?.focus();
		};
	}, [loadOptions]);

	useEffect(() => {
		if (options === null) {
			return;
		}
		if (options.password) {
			firstField.current?.focus();
		} else if (options.passkeys.length > 0) {
			passkeyButton.current?.focus();
		}
	}, [options]);

	const finish = () => {
		setBusy(false);
		answerConfirmation(true);
	};

	const submitPassword = () => {
		if (password === "") {
			setProblem("Enter your password.");
			return;
		}
		setBusy(true);
		setProblem(null);
		void confirmWithPassword(password, options?.totp === true ? code : "")
			.then(finish)
			.catch((error: unknown) => {
				setBusy(false);
				setProblem(said(error));
			});
	};

	const usePasskey = () => {
		if (options?.passkey === null || options?.passkey === undefined) {
			setProblem("This account has no passkey.");
			return;
		}
		setBusy(true);
		setProblem(null);
		void getPasskey(options.passkey)
			.then(async (result) => {
				if (result.kind === "cancelled") {
					setBusy(false);
					return;
				}
				if (result.kind === "unsupported") {
					setBusy(false);
					setProblem("This browser can't use passkeys.");
					return;
				}
				await confirmWithPasskey(result.credential);
				finish();
			})
			.catch((error: unknown) => {
				setBusy(false);
				setProblem(said(error));
				// (A challenge counts once: the next try needs a new one from udl.)
				void getConfirmOptions()
					.then(setOptions)
					.catch(() => undefined);
			});
	};

	const cancel = () => {
		answerConfirmation(false);
	};

	return (
		<dialog
			ref={dialogRef}
			className="modal"
			open
			aria-modal="true"
			aria-labelledby="confirm-it-title"
			onKeyDown={(event) => {
				if (event.key === "Escape") {
					event.preventDefault();
					cancel();
					return;
				}
				if (event.key !== "Tab" || dialogRef.current === null) {
					return;
				}
				const items = focusableIn(dialogRef.current);
				if (items.length === 0) {
					event.preventDefault();
					return;
				}
				const first = items[0];
				const last = items[items.length - 1];
				if (first === undefined || last === undefined) {
					return;
				}
				const active = document.activeElement;
				if (event.shiftKey && active === first) {
					event.preventDefault();
					last.focus();
				} else if (!event.shiftKey && active === last) {
					event.preventDefault();
					first.focus();
				}
			}}
		>
			<div className="modal-box">
				<h3 id="confirm-it-title" className="text-lg font-bold">
					Confirm it's you
				</h3>
				{question.reason === null ? null : <p className="pt-2 text-sm">{question.reason}</p>}
				{problem === null ? null : (
					<p role="alert" className="alert alert-error mt-3 text-sm">
						{problem}
					</p>
				)}
				{options === null ? (
					problem === null ? (
						<p className="py-4 opacity-70">Loading ways to confirm…</p>
					) : (
						<div className="py-4">
							<button type="button" className="btn btn-outline" onClick={() => loadOptions()}>
								Try again
							</button>
						</div>
					)
				) : (
					<div className="space-y-3 py-4">
						{options.password ? (
							<form
								className="space-y-2"
								onSubmit={(event) => {
									event.preventDefault();
									submitPassword();
								}}
							>
								<label className="form-control w-full">
									<span className="label-text">Password</span>
									<input
										ref={firstField}
										type="password"
										className="input input-bordered w-full"
										value={password}
										onChange={(event) => setPassword(event.target.value)}
										autoComplete="current-password"
									/>
								</label>
								{options.totp ? (
									<label className="form-control w-full">
										<span className="label-text">Second-factor code</span>
										<input
											type="text"
											inputMode="numeric"
											className="input input-bordered w-full"
											value={code}
											onChange={(event) => setCode(event.target.value)}
											autoComplete="one-time-code"
										/>
									</label>
								) : null}
								<button type="submit" className="btn btn-primary" disabled={busy}>
									{busy ? "Confirming…" : "Confirm"}
								</button>
							</form>
						) : null}
						{options.passkeys.length > 0 ? (
							<button
								ref={passkeyButton}
								type="button"
								className="btn w-full"
								disabled={busy}
								onClick={usePasskey}
							>
								Use a passkey
							</button>
						) : null}
					</div>
				)}
				<div className="modal-action">
					<button type="button" className="btn" onClick={cancel}>
						Cancel
					</button>
				</div>
			</div>
		</dialog>
	);
}

export function ConfirmItHost() {
	const question = useConfirmation();
	if (question === null) {
		return null;
	}
	return <ConfirmItDialog question={question} />;
}
