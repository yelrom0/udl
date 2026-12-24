/**
 * A new way in (32.16): a hub admin's one-use reset link, using the shared new-sign-in flow
 * with the reset's own words and calls.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
	acceptPasswordReset,
	finishPasskeyReset,
	lookupReset,
	startPasskeyReset,
	startPasswordReset,
} from "../people/api";
import { type HeldLink, NewSignIn } from "../people/NewSignIn";

export const Route = createFileRoute("/reset")({
	component: ResetPage,
});

// (The layout swaps when the session becomes signed in, which remounts this page after the
// address bar has been cleaned: the token is kept here, in memory only, until the page leaves.)
const held: HeldLink = { token: null, accepted: false };

function ResetPage() {
	return (
		<NewSignIn
			held={held}
			idPrefix="reset"
			lookup={lookupReset}
			words={{
				loading: "Reading your reset link…",
				errorTitle: "Reset your sign-in",
				noToken: "This reset link has no token.",
				acceptPassword: "Set a new password",
			}}
			handle={false}
			totpUser={(reset) => reset.user}
			heading={(reset) => (
				<>
					<h1 className="card-title text-2xl">Reset your sign-in</h1>
					<p className="mt-1 text-sm opacity-75">
						Choose a new way in for {reset.user}
						{reset.display_name && reset.display_name !== reset.user
							? ` (${reset.display_name})`
							: ""}
						.
					</p>
				</>
			)}
			intro={
				<p className="mt-2 text-sm">
					Your old passkeys, password, authenticator app and recovery codes stop working, you are
					signed out everywhere, and programs you connected must be connected again.
				</p>
			}
			beginPassword={(token) => startPasswordReset(token).then((answer) => answer.secret)}
			acceptPassword={(input) =>
				acceptPasswordReset({
					token: input.token,
					password: input.password,
					code: input.code,
				}).then((answer) => answer.recovery_codes)
			}
			startPasskey={(token) => startPasskeyReset(token)}
			finishPasskey={(token, credential, name) => finishPasskeyReset(token, credential, name)}
		/>
	);
}
