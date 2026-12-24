/**
 * Accepting an invitation (32.4): the shared new-sign-in flow, with the workspace's words and
 * the invitation's own calls.
 */

import { createFileRoute } from "@tanstack/react-router";
import {
	acceptPasswordInvite,
	finishPasskeyInvite,
	lookupInvite,
	startPasskeyInvite,
	startPasswordInvite,
} from "../people/api";
import { type HeldLink, NewSignIn } from "../people/NewSignIn";

export const Route = createFileRoute("/invite")({
	component: InvitePage,
});

// (The layout swaps when the session becomes signed in, which remounts this page after the
// address bar has been cleaned: the token is kept here, in memory only, until the page leaves.)
const held: HeldLink = { token: null, accepted: false };

function InvitePage() {
	return (
		<NewSignIn
			held={held}
			idPrefix="invite"
			lookup={lookupInvite}
			words={{
				loading: "Reading your invitation…",
				errorTitle: "Invitation",
				noToken: "This invitation link has no token.",
				acceptPassword: "Create account",
			}}
			handle
			totpUser={(_invite, handle) => handle}
			heading={(invite) => (
				<>
					<h1 className="card-title text-2xl">Join {invite.workspace}</h1>
					<p className="mt-1 text-sm opacity-75">
						You've been invited to {invite.workspace} as {invite.role} ({invite.email}).
					</p>
				</>
			)}
			beginPassword={(token) => startPasswordInvite(token).then((answer) => answer.secret)}
			acceptPassword={(input) =>
				acceptPasswordInvite({
					token: input.token,
					handle: input.handle,
					display_name: input.displayName,
					password: input.password,
					code: input.code,
				}).then((answer) => answer.recovery_codes)
			}
			startPasskey={(token, handle, displayName) => startPasskeyInvite(token, handle, displayName)}
			finishPasskey={(token, credential, name) => finishPasskeyInvite(token, credential, name)}
		/>
	);
}
