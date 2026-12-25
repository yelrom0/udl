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

## What is recorded

- Every operation that changes something is one entry: who, through what interface, for
  whom, the operation, its target, the outcome and any error.
- Reads are recorded when `[audit] reads = true` and for sensitive operations.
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
