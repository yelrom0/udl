# Audit log

udl keeps an append-only audit log of what is done to it and, while the log is on, of what
an AI asked it and what it was answered. The log is off by default.

## Turning it on

In a single udl, the owner switches the log with `udl audit on` and `udl audit off` (or
`POST /hub/audit` as the owner). On a hub, a hub admin switches it the same way. The
`[audit] enabled` setting in the config file is read at startup: when it differs from what
was stored last, that change is written as `audit.turned_on` or `audit.turned_off` by the
config file. A log that cannot be written never stops udl from starting: turning off goes
without the entry, and turning on warns and refuses changes until the entry can be written.

## Choosing what is recorded

The owner (on a hub, a hub admin) chooses which kinds of calls get an entry and what an
entry holds. The question is asked before anything is read, redacted, hashed or kept, so
what is turned off is never gathered and leaves no byte in udl's files or log. An entry
always has its time, who (with the person an agent acts for), what was done, on what, the
result and its place in the chain; what was left out by choice is named in `left_out`.

Kinds (`[audit.record]`):

| Kind | What it is | Default |
|---|---|---|
| `changes` | a call that changes something, by a person | on |
| `automations` | a call by an automation, a schedule or udl itself | on |
| `ai_changes` | a change by an AI | on |
| `ai_reads` | an AI's reads | on |
| `reads` | a person's reads | off |
| `sensitive_reads` | transcripts, exports, the log itself, somebody else's sessions | on |
| `refused` | calls that were refused, failed, or found nothing (not found), of the kinds above | on |
| `streams` | live views opening and closing | on |
| `sign_ins` | MCP clients connecting (`mcp.connected`) | on |

Details (`[audit.details]`): `request` (the request's values), `ai_contents` (what an AI
asked and was answered, whole), `address`, `program` (the user agent), `credential` (which
token or session, and a device's name) and `links` (the run, chat, agent session or request
id it belongs to). All are on
by default. With `ai_contents` off, `asked` and `answered` are empty and a stream has no
digest. The entry's `changed` field is kept in the model, but udl does not fill it yet and it
has no choice here; `[audit.details] changed` is refused like any unknown name.

Three sets fill in the choices: **Least** (changes, automations, AI changes, refused,
sign-ins; no details), **Standard** (the defaults above) and **Everything** (every kind and
detail). Change them with `udl audit record --set least`, `udl audit record --off address
--on reads` (or `POST /hub/audit/choices`); `udl audit record` shows them. The change is
recorded as `audit.choices_changed`, whatever is chosen. `[audit.record]` and
`[audit.details]` in the config file beat the stored choice and cannot be changed from the
page; `[audit] reads = true` means `reads` on only where `[audit.record]` says nothing about
`reads`. The settings are stored in the hub's
database, so a choice counts from the next call in every process and workspace; what was
written before stays as it is.

Room: each entry is a few hundred bytes plus its request, target and origin. The two
expensive details are `request` (up to `max_field` per value, cut with a hash when longer)
and `ai_contents` (a compressed copy of every AI request and answer, whole; around 1.3 KB
per call, so ~1.3 MB a day at 1,000 calls). Turning off `ai_contents` saves the contents
and the two digests; turning off `request` leaves only who, what, on what and the result.

## What is recorded

- Every operation that changes something is one entry: who, through what interface, for
  whom, the operation, its target, the outcome and any error.
- Reads are recorded when `[audit] reads = true` and for sensitive operations.
- A call that names something not there is recorded as `not_found`; when the thing exists
  but the caller may not see it, the same "nothing called that here" answer is recorded as
  `refused`. Before this version, a look-up of something that isn't there reads `refused`;
  entries are chained by their hashes and are never rewritten.
- Every call by an AI — an agent, an MCP client such as Claude Code or claude.ai, a
  session udl knows as an AI's, or an AI step of an automation — is recorded whether it
  reads or changes, and whether it succeeds, is refused or fails. `[audit] reads` does not
  switch this off. A connection over MCP writes its own `mcp.connected` entry with the
  client's name and version.
- A stream (an events stream, a session's live view, a download's events or an MCP
  stream) writes one entry when it opens and one when it closes, with how many items went
  out and the digest of them all.
- For an AI call the entry also carries `asked` and `answered`: the SHA-256 of the
  canonical JSON (RFC 8785) of what was asked and what came back, after redaction. The
  contents themselves are stored once per log, compressed, in an append-only table. Equal
  contents are stored once. They are kept whole, however long, so they take up room
  (roughly a compressed copy of every AI request and answer while the log is on).
  Changing, removing or swapping a stored content makes verification fail at the entry
  that names it.

## Redaction

Requests and answers are redacted before they are hashed or stored: secret fields,
one-time values such as a new token or an invitation's link, the values in udl's secret
store, and well-known token shapes are replaced with `<secret>`. A file is its name, size
and SHA-256. In the entry's own `request`, long text is cut to a head, its length and a
SHA-256 (`[audit] max_field`); the stored contents of what an AI asked and was answered
are kept whole, with secrets still masked. A request that does not validate is recorded
by field names and error places and types only, never by value.

## Reading and verifying

- `udl audit show <seq>` shows one entry: who asked, through what client and for whom,
  what was asked and what was answered, next to each other. `get_audit_entry` is the API
  and MCP form.
- `audit.read` lets someone see the entry. The contents and digests also need the
  permission the recorded call itself needed, so the log gives nobody what they could not
  have read otherwise. Everyone else with `audit.read` sees that there was a request and
  an answer, and their sizes; without the recorded call's permission, `request` shows
  only the field names, for every entry including a person's.
- `udl audit verify` checks the hash chain, the signed checkpoints and the stored
  contents, and names the first bad entry. It works whether the log is on or off. The
  report says up to which entry the log is signed (`signed_up_to`), names the entries
  after the last checkpoint as not signed yet, and fails with `no signature for entries
  M to N, though one was due` when more than 2,000 entries in a row have no checkpoint
  (between two checkpoints or at the end). A checkpoint counts as signed only with this
  hub's own published keys, or with a key this hub accepted for that log when the log was
  imported. Any other key gives the finding `the checkpoint at entry N is signed with a key
  this hub does not know`, `ok` is false and `foreign_key` names the unknown key. Only the
  import's own check of an export file trusts the public keys carried in that file; the
  import then records them as accepted for that log, with their times and who imported it.
  Exports carry those public keys beside the log, so a rotated key still verifies.
- `get_audit_status` lists the accepted keys with their log, key, when they signed and who
  imported them. Compare a newly accepted key with the other hub's published keys at
  `/.well-known/udl-audit-keys.json` before trusting an import.
- If the signing key in the secret store is missing or different from the published one,
  the old key gets its `until`, the store's key becomes `current`, a warning is logged and
  shown by `get_audit_status`.
- For `get_audit_entry` the AI's own entry records the numbers of the entries that were
  shown, not their contents, so the log does not hold copies of itself.

## What the audit log cannot show

- udl sees what an AI asks udl, not the conversation it is in.
- A program that runs the `udl` command with a person's own token looks like that person.
- While the log is off, nothing of what an AI asked or was answered is stored, and no
  answer is held back for it.
