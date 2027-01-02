# People, roles and signing in

This guide takes a hub from its first hub admin to a team that can sign in, use workspaces and
agents, and lose access again when they should. It assumes a hub set up as
[docs/hub.md](hub.md) describes, with `[hub] public_url` set.

## The first hub admin

On the hub's machine, invite yourself as a hub admin:

```sh
udl users invite you@example.com --hub-admin
```

The command prints a one-use link, `https://hub.example.com/ui/invite#…`, that lasts seven days.
Open it in a browser. It asks for a handle (the name people see, such as `alice`), your name, and
how you want to sign in: a passkey, or a password with an authenticator app. A passkey is the
recommended way. With a password and authenticator app, udl shows a QR code to scan, then shows
your recovery codes once; save them somewhere safe and tick that you have.

When you accept, you are signed in and you are a hub admin: you may invite and manage people,
create workspaces, and see every workspace. Hub admin is separate from a workspace role.

## Inviting people and roles

Invite somebody to a workspace from the web UI (**Members**) or from the hub's machine:

```sh
udl users invite bob@example.com --workspace default --role member
```

They get their own one-use link, like yours; opening it asks them for a handle and a way to sign
in, then puts them in the workspace. You can list and revoke invitations with `udl users invites`
and `udl users revoke-invite`.

A workspace role says what somebody may do in that workspace:

| Role | May do |
|---|---|
| `owner` | `*` — everything in the workspace, including deleting it and changing its owners |
| `admin` | `*.read`, `*.write`, `*.admin`, `decide.*`, `audit.read`, `analytics.read`, `pages.publish`, `sessions.read`, `local.run`, `orch.agents`, `mcp.connect` — everything except deleting the workspace, changing its owners, or the hub itself |
| `member` | `*.read`, `*.write`, `mcp.connect` — read and write in the workspace, and connect MCP clients |
| `guest` | Nothing from the workspace role; only what a project role gives |
| `agent-worker` | `orch.work`, `github.pull` — an implementer's own work |
| `agent-supervisor` | `orch.work`, `github.pull`, `orch.supervise`, `orch.agents` — a manager's work and passing up or closing its reports' questions |
| `agent-makes-agents` | `orch.agents` — making agents below it, within its own rights and limits |
| `agent-assigns` | `orch.assigns` — assigning work to its reports |
| `agent-answers` | `orch.answers` — answering its reports' questions |
| `agent-reviews` | `orch.review` — reviewing its reports' pulls |
| `agent-plans` | `orch.plan` — sizing and planning its reports' work |
| `agent-reviewer` | `orch.work`, `orch.supervise`, `orch.assigns`, `orch.answers`, `orch.review`, `orch.plan`, `orch.review_all` — a reviewer, which may call every non-admin orch operation |
| `automation-basic` | `*.read`, `*.write`, `decide.answer`, `decide.assign`, `decide.merge`, `decide.done`, `orch.work`, `orch.supervise`, `orch.assigns`, `orch.answers`, `orch.review`, `orch.plan`, `github.pull` — what an automation does by default |

Project roles add access inside one project: `maintainer`, `contributor` or `viewer`. A
workspace `guest` has only what those give, so without a project role a guest can see almost
nothing. A hub admin has everything everywhere, without being a member of each workspace.

## Signing in

People sign in at `https://hub.example.com/ui/` with a passkey, or with their handle, password and
the six-digit code from their authenticator app. A recovery code works in place of the app's code,
once each.

On a hub, the workspace's name beside the **udl** logo opens a menu of the workspaces you may
open. Choosing one takes you to the same page in that workspace when the new workspace has it
(a page of one task, question or agent, a panel, or a plugin the workspace does not have opens
the start page), at `/ui/w/<workspace>/…`; a copied address opens the same page in the same
workspace. Plain `/ui/…` opens the workspace you chose last (kept with your account), else `default`,
else the first you are a member of; only the menu remembers that choice, not a link somebody
sends you.
On a phone the menu is at the top of the navigation drawer. Somebody who may open only one
workspace, and a udl without a hub, see no menu. The workspaces the menu lists are the ones the
server says you may open: your memberships, and for a hub admin every workspace. A workspace
that is suspended, gone or not yours says so in one sentence and leaves the menu open to choose
another.

On the **Account** page a person can:

- add another passkey, and rename or remove one; a passkey is named so more than one can live on
  the same account;
- change their password or replace the authenticator app, seeing new recovery codes once;
- see and end their browser sessions and their personal tokens;
- see and disconnect connected programs.

Changing a password, adding or removing a passkey, or replacing the second factor asks **Confirm
it's you** first, with a passkey or a password and code; a sign-in from the last ten minutes
already counts. Removing the last way in is refused, so nobody locks themselves out. Removing the
passkey this browser signed in with signs that browser out; removing another passkey leaves you
signed in. If you were signed out by removing that passkey, the sign-in page says so and asks you
to sign in another way.

`udl login https://hub.example.com` signs a client in through the browser; `udl --hub <name> me`
shows who you are on this hub. The login keeps the workspace chosen in the browser (or
`--workspace <name>` / `$UDL_WORKSPACE`); `udl login --token` keeps `default` unless
`--workspace` is given. Later `udl --hub <name>` commands use that workspace, and `-W <name>`
overrides it for one command.

## Typing with Vim's or Emacs' keys

**Account** → **Typing** offers Normal, Vim and Emacs. The choice belongs to your account, so it
holds in every workspace and on every computer you sign in on, and open pages follow at once. It
works in every text box with more than one line: comments, answers, results, specs, chats, briefs
and the settings forms. Fields with one line, such as a search, stay as the browser makes them.

- **Vim:** a box opens in Insert mode, and the line under it shows the mode. `:w` does what the
  box's own button does, and `:q` leaves the box and keeps the text. Escape goes to Normal mode
  first; pressed again, it closes a dialog or a list.
- **Emacs:** the usual keys for moving, marking, cutting and pasting. `C-x C-s` does what the
  box's own button does. Chrome on Windows and Linux keeps Ctrl+W, Ctrl+N and Ctrl+T for itself:
  copy with Alt+W, and move with the arrow keys.
- **Both:** Tab goes to the next field. In a chat, Enter sends and Shift+Enter starts a new line.

A phone has no Escape key, so udl always types normally there. Your own key maps (a `.vimrc`)
aren't read.

## When somebody cannot get in

By default, too many wrong tries lock an account for fifteen minutes (ten failures) or a client
address for fifteen minutes (100 failures); a restart clears the counts. A hub admin can see the locks and
clear one on the **Hub** page, or from a logged-in hub (`udl --hub <name> users locks`,
`udl --hub <name> users unlock --user bob`, `udl --hub <name> users unlock --address 192.0.2.10`).

If somebody has forgotten their password, lost their authenticator app and has no recovery code,
send them a new sign-in link:

```sh
udl users reset-sign-in bob
```

The link, `https://hub.example.com/ui/reset#…`, lasts 24 hours and replaces any earlier reset link
for that person. Opening it ends all their sessions, makes their old passkeys, password,
authenticator app and recovery codes stop working, and lets them choose a new way in and get new
recovery codes. A disabled account cannot be reset until it is enabled.

## Taking access away

Change a role, remove somebody from a workspace, or disable the whole account:

```sh
udl users set-role bob admin --workspace default
udl users rm bob --workspace default
udl users disable bob
udl users enable bob
```

Changing a role or removing somebody from a workspace takes effect on their next call. Disabling
an account signs them out everywhere, revokes their personal tokens, and ends their connected
programs. Open browser views and MCP connections are told at once and close, rather than waiting
for their next check. You cannot disable your own account; ask another hub admin.

A hub admin can also give or take hub admin rights:

```sh
udl users hub-admin bob --hub-admin
udl users hub-admin bob --no-hub-admin
```

You cannot change your own hub admin rights either.

Changes you make yourself leave no notice; what somebody else changes about your access does.
A shield in the header (**News about your access**) lists what you haven't read yet, as it happens
and whichever workspace you are in: a membership added or removed, a role changed, hub admin given
or taken, a sign-in reset, a passkey or password added, a passkey removed, or another device signed
in to your account. Each entry says in which workspace, by whom and when. There is nothing to do if
you recognise it. If you don't, **Not you?** under a sign-in or a new password leads to where you
can end that session or look at your password. **Mark as read** empties the list, and the shield
goes. The **Account** page keeps the whole list under the same name. If the change was made by an
agent, a device or the server's key rather than a person, the notice says which kind it was.
`udl --hub <name> notices` lists them and `udl --hub <name> notices seen` marks them seen.

## Personal tokens and connected programs

A personal access token lets a script or a program act as the person who made it. Make one on the
**Account** page, choosing what it may do and which workspaces it may use; the token is shown once.
List and revoke them from the page, or from the hub's machine:

```sh
udl tokens create "laptop" --scope read --workspaces default --user bob
udl tokens rm <token-id>
```

A connected program (an MCP client or another OAuth application) is listed under **Account →
Connected programs** with what it may do and where. Disconnect one there.

## Setting up with your AI

**Account → Set up with your AI** shows a prompt to paste into an AI program. The prompt names
this udl's address and workspace, what udl is, the steps to take, and the rules for the AI: change
nothing else on the computer, and never ask for a password, a token or the address from the
sign-in page in the chat. A Copy button copies the prompt. After Copy (or copying a single step),
the page checks every five seconds for up to ten minutes, and when it gets focus, and says by name
when a new program appears under **Connected programs**. Under the prompt, choose your program
from the list to see its steps one by one — commands with Copy, sentences plain — and its note;
everything can be done without an AI.

A hub with no public address (`[hub] public_url` not set) shows one sentence and no steps:
This hub has no public address yet, so programs cannot connect until a hub admin sets [hub] public_url (see docs/hub.md).
A person who may not connect programs sees the refusal sentence instead. `udl setup` and `udl setup --json` show the same text and steps, and also give
the address, workspace, check operation and each program's steps and notes.

On a hub, the address is the workspace's `https://hub.example/w/default/mcp` (with the hub's own
address and workspace). On a standalone udl, the address is `udl mcp` (stdio, no key needed).

For Claude Code (https://docs.claude.com/en/docs/claude-code/mcp):

```sh
claude mcp add --transport http udl https://hub.example/w/default/mcp
claude mcp login udl
```

For claude.ai:

- Open https://claude.ai, then choose Customize → Connectors, "+" Add, and "Add custom connector".
- Enter https://hub.example/w/default/mcp, check the sign-in method Claude found (OAuth), choose Add, then Connect and sign in.

Claude reaches the hub from the internet, so the hub's address must be reachable from there. On a
Team or Enterprise plan an owner adds the connector first. Guide:
https://support.claude.com/en/articles/11175166-get-started-with-custom-connectors-using-remote-mcp.

For Claude Code in the app:

- In Claude Code in the app, open Customize → Connectors, choose Add custom connector, and enter https://hub.example/w/default/mcp.
- Choose Add, then Connect and sign in.

For Codex (https://developers.openai.com/codex/mcp):

```sh
codex mcp add udl --url https://hub.example/w/default/mcp
codex mcp login udl
```

For OpenCode (its guide, https://opencode.ai/docs/mcp-servers/, also shows adding a remote MCP
server in its config):

```sh
opencode mcp add udl --url https://hub.example/w/default/mcp
opencode mcp auth udl
```

Run it where the browser is.

For Gemini CLI (https://geminicli.com/docs/tools/mcp-server; add `--scope user` to make the server
available in every folder):

```sh
gemini mcp add --transport http udl https://hub.example/w/default/mcp
```

Start gemini, then run /mcp auth udl and sign in in the browser.

For another MCP program, use its plain streamable HTTP configuration:

```json
{"mcpServers": {"udl": {"type": "http", "url": "https://hub.example/w/default/mcp"}}}
```

A program without MCP support can use the `udl` command from its terminal when `udl` is
installed.

On a standalone udl (no hub), the same programs use stdio instead:

```sh
claude mcp add udl -- udl mcp
codex mcp add udl -- udl mcp
opencode mcp add udl -- udl mcp
gemini mcp add udl udl mcp
```

```json
{"mcpServers": {"udl": {"command": "udl", "args": ["mcp"]}}}
```

On another computer, use the same add commands as on this computer, then sign in with these
commands instead of the browser-callback ones:

```sh
claude mcp login --no-browser udl
codex mcp login --no-browser udl
opencode mcp auth udl
```

Run it where the browser is.

```sh
udl setup
udl setup --json
```

### Connecting a program on another computer

A program that listens only on this computer (an MCP client such as Claude Code) signs in with a
loopback callback address. If you started the program on another computer — for example Claude
Code running on a server you reached over SSH — the browser on your own computer cannot load that
`localhost` address. After **Allow**, the consent page therefore stays on udl and asks **Where is
the program running?**, with two equal ways to finish the sign-in:

- **On another computer, for example over SSH:** copy the address the page shows and paste it into
  the terminal where you started the program. With Claude Code:

  ```sh
  claude mcp login --no-browser <name>
  ```

  Open the address it prints on your own computer, allow it, then copy the address from the page
  and paste it back into the terminal. The address holds a sign-in code: whoever has it can
  connect as you, so paste it only into a terminal where you started this sign-in yourself, and
  never send it to anyone. It works for 10 minutes (60 seconds for a program at a web address).

- **Forward the callback port over SSH** so your browser can reach the program's port, and nothing
  has to be copied. On your own computer, open the tunnel:

  ```sh
  ssh -L 54109:localhost:54109 you@server.example
  ```

  Then, in the SSH session on the server, add the program and sign it in:

  ```sh
  claude mcp add --transport http --callback-port 54109 <name> https://udl.example.com/w/default/mcp
  claude mcp login --no-browser <name>
  ```

  Open the address Claude Code prints in the browser on your computer, allow it, and choose
  **On this computer → Continue to <name>**, which opens the program's address in a new tab.

The same two ways are shown after **Don't allow** ("Not allowed: the program gets no access"), so
the refusal reaches the program on the other computer too. The address is kept only in the page's
memory: never in udl's address bar, its history, a log or the browser's storage, and it is
forgotten when the page is left or the time is over.

People make and revoke their tokens and disconnect programs on the **Account** page. On the hub's
own machine, the CLI can make and revoke a person's tokens for them; no token, program or agent
can manage tokens or disconnect programs. Accounts and credentials — password, second factor,
recovery codes and passkeys — are managed only in the browser, never through the CLI or MCP. A
hub admin can reset somebody's sign-in, and can set up a security key for them.

## Setting up a security key for somebody

A hub admin can hand somebody a security key (a YubiKey, for example) and set it up for their
account. On **Members** (or the hub admin's list of users on the **Hub** page) choose **Set up a
security key** beside the person. The page asks you to confirm it's you, then asks for the key's
name ("Bob's YubiKey") and for the key to be held to the computer. Whoever holds the key and knows
its PIN can sign in as that person, so hand over the PIN too; when they aren't in the same place,
send a reset link instead (the page has a button for it). The person sees the new key on their
**Account** page, gets a notice that you added it, and can remove it there.

## Agents

Every agent has an owner: the person whose rights it acts with. An agent can never do more than
its owner can do, and it never gets hub rights; it is also held to its own role's permissions.
Only a hub admin or the server's owner may give an agent to somebody else, and only the server's
owner may give an agent to the server's owner. Changing an agent's owner deletes its tokens, since
it then acts with the new owner's rights. See [docs/orchestrator.md](orchestrator.md) for agents,
managers and their work.
