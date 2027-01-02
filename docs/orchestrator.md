# The orchestrator

udl's orchestrator (`orch`) runs a team's work. A **project** holds **features**, a feature holds
**tasks**, and a task is given to a person or to an agent. An agent works its task in a worktree of
its own, pushes a branch, opens a pull request and says when it is ready; the pull is merged by a
person, by the task's agent where the project allows it, or by a merger agent (auto merge).
Everything that waits on a person — a pull to merge, a question an agent asked, something only a
person can do — is in one inbox.

It is an app plugin (`udl.apps`): every operation below is also a route (`POST /plugins/orch/<op>`),
an MCP tool (`orch_<op>`), and a page in the web UI (the board, the agents, the inbox, chat, and
progress).

## Contents

- [The parts](#the-parts)
- [Guards](#guards)
- [A walkthrough](#a-walkthrough)
- [Agents on another host](#agents-on-another-host)
- [Events](#events)
- [Settings](#settings)


## Guards

A **guard** is a command a repo runs to check a push, or on request. Each guard has a name, a title,
its `command` (an argv, not a shell line), when it runs (`push` before a push, or `request` only when
asked for), whether it is `required`, its `step`, an optional time limit (`within`, minutes), memory
limit, `paths` globs and `env` values. A guard set on the project applies to every repo of it; a
repo's own guard of the same name replaces it, and `off` switches it off for that repo.

Guards in the same `step` run side by side; a step starts only when the step before it ended with no
failed required guard. If a required guard fails, the others of its step are stopped, later steps are
not run, and the push ends failed with that guard's exit code and the end of its output. A guard that
is not required does not stop a push. A guard can be limited by time and memory; it is stopped at its
limit. `paths` are git-style globs (`**`, `*`, a folder ending in `/`): a push guard whose paths match
no changed file is left out and says so. On request a single guard can be run with `orch_run_checks`
(`udl orch guards run 12.1 e2e`).

A new repo starts with the defaults that fit its checkout (a Makefile, uv, pnpm, yarn or npm); see
and change them under Settings → Guards or with `udl orch guards`. A repo that already exists keeps
its guards; its page offers the defaults that fit with **Use these**, and nothing changes until
then. When a repo's checkout can't be looked at, the Guards page says why in one line. **Back to the default** restores one guard to the default that fits. A repo's own
guards and project-wide guards are edited in Settings → Guards, or with `udl orch guards list`,
`udl orch guards set` and `udl orch guards remove`.

A push whose branch changes one of the project's `guard_files` (by default `Makefile`,
`package.json`, `pyproject.toml`, `Containerfile` and `.github/workflows/**`) goes on, and the pull
request and Ready to merge say which files: "Changes its own checks: …". The task page shows the
guards of the last push in plan order, with their result, time and the end of the output (open for
the one that failed). A guard that passed for the same commit, base, host and settings is used again
on the next push of that commit, marked "used again".

A Python repo's guards:

```sh
udl orch guards set --project app --name format --guard '{"command":["uv","run","ruff","format","--check","."],"title":"Format","on":"push","step":1}'
udl orch guards set --project app --name unit --guard '{"command":["uv","run","pytest"],"title":"Unit tests","on":"push","required":true,"step":2,"within":20,"paths":["src/**","tests/**"]}'
udl orch guards list --project app
```

A web repo's guard:

```sh
udl orch guards set --project web --name lint --guard '{"command":["pnpm","lint"],"title":"Lint","on":"push","required":true,"step":1,"paths":["**/*.ts","**/*.tsx"]}'
```

A mixed repo, a Python API and a web client, in three steps:

```sh
udl orch guards set --project mixed --name lint-python --guard '{"command":["uv","run","ruff","check","."],"title":"Python lint","on":"push","required":true,"step":1}'
udl orch guards set --project mixed --name lint-web --guard '{"command":["pnpm","lint"],"title":"Web lint","on":"push","required":true,"step":1}'
udl orch guards set --project mixed --name unit --guard '{"command":["uv","run","pytest"],"title":"Unit tests","on":"push","required":true,"step":2}'
udl orch guards set --project mixed --name build-web --guard '{"command":["pnpm","build"],"title":"Web build","on":"push","required":true,"step":2}'
udl orch guards set --project mixed --name e2e --guard '{"command":["pnpm","e2e"],"title":"End to end","on":"push","required":false,"step":3,"paths":["web/**"]}'
```

The pull request's **Local gates** block lists each guard of the plan in order, with its result,
exit code, time, "used again", "not required" and why one was left out.

### Guards in containers

A guard can run in a container instead of on the host: set `run_in` to `"container"` and give an
`image` (a project or repo can set both as defaults for its guards; a guard's own value wins). The
image reference is checked (a name with registry, port, path, tag or digest; never an option).

What is inside: the container starts from the job's commit in a clean copy (its own `.git`, no
remote, no alternates, hooks off, no filter or smudge programs), with a read-only root, a `tmpfs`
at `/tmp` and `HOME=/tmp`, no added capabilities, `no-new-privileges`, a pid limit, the guard's
memory cap (`--memory` and the same `--memory-swap`), the host user's uid and gid (rootless Docker
uses `0:0`; Podman keeps the caller's id), and only the guard's environment (passed through
`create --env-file /dev/stdin`, never in argv or the engine's own environment). `CI=1` is set.
The host's home, SSH keys, udl's data, other tasks' worktrees, the engine socket, `/sys`, devices
and the host's process list are not inside. Network is open unless the guard sets `network: "none"`.
Without a network, the image a guard builds from its `containerfile` is built without one too
(`--network=none`), and a build takes the guard's memory cap where the builder can limit it
(Docker's buildx `--resource memory=…`, or Podman's `--memory`; where it cannot, the build's
output says so). A guard without a network therefore needs an `image` that already has everything
it runs, or a `containerfile` that needs no download: its bases and packages already there or
copied from the repo.

Caches: a container guard gets a cache volume at `/cache`, with `XDG_CACHE_HOME=/cache`,
`UV_CACHE_DIR=/cache/uv`, `PIP_CACHE_DIR=/cache/pip`, `npm_config_store_dir=/cache/pnpm` and
`UV_LINK_MODE=copy` unless the guard sets them itself. A run of the base branch writes the repo's
cache; a task's run gets a task volume filled once from the repo's and never writes back. If a
cache cannot be made ready the guard still runs, without a cache, and its output says so in one
line. Task volumes are removed when the task is merged, done or cancelled and at start for
finished tasks; a volume is only ever removed when it carries this udl's owner label.

Which engine: each host chooses `auto` (rootless Podman first, else Docker), `podman` or `docker`;
`udl hosts check` names both and Docker's socket. A chosen engine that is not there fails the guard
and names it; it never falls back to the other. Containers are created, started, inspected for
exit code and `OOMKilled`, and removed in a shielded `finally`, so a stop or restart leaves no
container behind. `udl` removes stale containers on hosts where a container guard has run, only
its own, and never a running job's.


### A guard with its own image and services

A container guard can build its own image from a `containerfile` in the repo (a path such as
`containers/guard.Containerfile`; either `containerfile` or `image`, never both). The build reads
the Containerfile from the job's commit out of the clean copy. It gets a folder of its own holding
only the files its `COPY` and `ADD` lines name, is cached by the hash of the Containerfile, those
files and its base images' digests, runs once per hash (others wait), has its own 20-minute limit,
and a stop ends it. Built images carry `udl-image` and `udl-owner` labels and are removed after 14
days without use; one without our label is never removed.

udl refuses a Containerfile that uses `# syntax=`, `# escape=`, `# check=` or a JSON first line;
heredocs or `ONBUILD`; `RUN` with any `--…` option, including `--mount=type=cache|secret|ssh`,
`--network=host` and `--security=insecure`; a `COPY`/`ADD` source outside the repo (also through a
symlink), or a pattern like `COPY . .` (name the files); or a base image without a digest. Only
`FROM`, `RUN`, `COPY`, `ADD`, `ENV`, `ARG`, `WORKDIR`, `USER`, `LABEL`, `SHELL`, `EXPOSE`, `CMD`,
`ENTRYPOINT`, `STOPSIGNAL`, `HEALTHCHECK` and `VOLUME` are allowed; `FROM scratch` and earlier
stages are fine.

A guard can also ask for helper services (`services`): each has an image by digest, plain `env`
values (a name or value that looks like a secret is refused), a `port`, a `ready` command, an
optional `memory` cap (1 GiB when nothing is said), `args` for the server itself after its image,
and `in_memory` folders kept in memory (`--tmpfs <path>:rw,size=<n>`, absolute paths only, no `:`
or `,`, at most 2 GiB each; an entry may be `path=size`, default 2g). Every guard and service
container gets `--ulimit nofile=64000:64000`, and `USER` and `LOGNAME` are `udl` inside. A service
runs on the job's own network, with no published port, the same hardening as the guard as far as
the image allows (only the named extra rights a known database image needs), and is gone with the
job. When the guard's network is `none`, the job's network is internal. The guard gets
`UDL_SERVICE_<NAME>_HOST` and `UDL_SERVICE_<NAME>_PORT` for each service. Service names match
`[a-z][a-z0-9-]{0,30}`.

A complete example: a PostgreSQL-backed test guard with its own image:

```sh
udl orch guards set --project app --name unit --guard '{"command":["uv","run","pytest"],"title":"Unit tests","on":"push","required":true,"run_in":"container","containerfile":"containers/guard.Containerfile","within":20,"memory":4294967296,"services":{"postgres":{"image":"postgres:18-alpine@sha256:8b91ad9fee480dd9c050dd82285299bd6922db2a7cf19afb00fdb936ec561ce5","env":{"POSTGRES_USER":"udl","POSTGRES_PASSWORD":"udl"},"port":5432,"ready":["pg_isready","-h","127.0.0.1"],"memory":536870912,"args":[],"in_memory":["/var/lib/postgresql=1g"]}}}'
```

A MongoDB example with its cache limit, arguments and in-memory data:

```sh
udl orch guards set --project app --name unit --guard '{"command":["uv","run","pytest"],"title":"Unit tests","on":"push","required":true,"run_in":"container","image":"python:3.12-slim@sha256:f184ac0582d6fbb935f7398493e0e2dc0a378afb0ee0ce9fe9cf42529e419f76","services":{"mongo":{"image":"mongo:8@sha256:34be06c7f5c32c92e765027e9a06b6dd7765906e724a809e3e988155695bf236","port":27017,"ready":["mongosh","--quiet","--eval","1"],"args":["--wiredTigerCacheSizeGB","0.25"],"in_memory":["/data/db=2g","/data/configdb=64m"]}}}'
```

The Guard page shows whether a newer image is out only when you ask with **Check for a newer
image**; it asks the registry without pulling (`docker buildx imagetools inspect` or `podman
manifest inspect`) and shows "a newer one is out", "up to date", or the problem.

## The parts

### Projects and repos

A project has a title, its **ground rules** (markdown, given to every agent on it), its merge policy,
an optional review bot, optional promotion branches, and one or more repos. A repo is a GitHub
repository (`yelrom0/udl`), the github account udl reaches it through (`github:work`), the branch its
pull requests go into, its **gate** (the argv run before a push, `make check` in udl's own), any
**named checks** beside it (`checks`: name → argv, e.g. `{"e2e": ["make", "e2e"]}`; `gate` is the
gate), and the path of its main checkout on each host.

An agent's worktree is made beside the main checkout, on the host the agent runs on, and taken away
when the task's session ends (a task the agent merged itself included).

### Features and tasks

A feature is a goal with a spec: `F-12`, or a key it was imported with (`22`). A task is one piece of
it: a key (`12.1`), a title, its spec, its size (in points: `S`, `M`, `L`, `XL` are 1, 3, 5, 8),
the tasks it **needs** (which must be merged first), a **hold** (built now, merged later), its links,
and its notes. A note is the record — never edited, only added. Points count only sized tasks: a
feature with unsized tasks says how many tasks are merged (`1 of 4 tasks · 3 without a size`), and a
forecast is only given when sized work is left and an enabled agent has worked hours to learn from.

| State | Mark | What it means |
| --- | --- | --- |
| `open` | `[ ]` | nobody has taken it |
| `queued` | `[ ]` | in an agent's queue, waiting its turn |
| `in_progress` | `[ ]` | the agent is on it |
| `blocked` | `[!]` | only a person (or its manager) can unblock it |
| `ready` | `[r]` | its pull is green and reviewed, waiting to be merged |
| `merged` | `[~]` | merged into its repo's base branch |
| `done` | `[x]` | reviewed against its spec, and closed |
| `moved` | `[m]` | taken from one agent for another |
| `cancelled` | — | it is not going to be done |

The moves a state may make are a table, so a task cannot be merged from `open`, and `done` is a
person's or a reviewer's mark, never an agent's own.

### Links and references

A task, feature, question or action keeps its **links**: a pull, an issue, a commit, a branch, a
CI run, a file or a URL, each with what is known of it (for a pull, its state, checks and review).
Saving a spec or note scans it for GitHub addresses and task keys in backticks, and a link that
is already stored is answered from the store before GitHub is asked.

A text drawn in the web UI also **references** udl's own things by key (`45.22`, `F-12`, `Q-3`,
`A-1`, `udl:task/udl/45.22`) and GitHub by address, `#254`, branch, commit or file path. The page
resolves them through `orch_references` and turns each one it knows into a link; a missing one
stays text. Only a project's own repositories are asked about, and a caller sees only references
that hang on a task they may read. The same answer is available on the command line:

```sh
udl orch references --project udl --refs 45.22 --refs '#254' --refs feat/45.22-text-links
```

The answer lists what was found in the order asked, and `later` names the references that were
not looked up this time (the request budget, the time or a failure), which may be asked again.

### Reports

A supervisor may write a **report** — a markdown summary of what is going on (up to 16 KiB) — for
the project's dashboard: `udl orch report --text "..."` (MCP `orch_report`, with an optional
`period_from`/`period_to`). `udl orch reports` lists them newest first by `at`, one project or every project
the caller may read whole (`--project`, `--limit` up to 100, `--offset`, `--until`; the answer also
has `newer` and `oldest_at` for the dashboard's date field); `udl orch reports rm <id>` deletes
one, by its author or somebody who may write to its project. Reports are immutable; a new report
publishes `orch.report.written` with its id, project and author, never its text.


### Agents

An agent is a named worker: a **runner** (which harness starts its sessions), a model, a **host**, a
**role**, the agent it reports to, its **brief** (markdown it is told of itself), and the projects it
works on. Its **token** is what it calls udl with, and its role decides what it may call:

| Role | What it may call |
| --- | --- |
| `implementer` | Its own work: read its task, note, link, ask, block, push, follow its pull, say it is ready, merge its own pull where the project allows it. Nothing that changes udl's setup |
| `manager` | An implementer's work, plus what it does for its reports: the powers it is given — `assign`, `answer`, `review`, `plan`, `agents` — each within its own subtree |
| `reviewer` | Every `orch_*` operation that is not admin, and nothing outside `orch` |

Anything else is refused, whatever a prompt, a bot's comment or a CI log says. What an agent is
given in its worktree is a token and udl's MCP endpoint: it never gets `git push` or `gh pr merge`.

An agent's tasks are its **queue**: `udl orch queue add 12.1 --agent claude`. A paused agent is
dispatched nothing (`udl orch agents pause`), a stopped session stays stopped, and `udl orch agents
send` types into a session that is running.

### Agents that make agents

An agent or automation given `orch.agents` may create and change agents
(`udl orch agents set --name trial --like deepseek-a --title "…" --max-open-tasks 1`), within the rights
it holds itself. Without `orch.admin` it is bound: it may only use `like` on itself, one below it
or one it made, may hand on only roles, projects and powers it holds, cannot change the machine,
harness, model connection or limits beyond the example's or its own and every maker above it, and is counted against
`agents_per_maker` together with every agent, chat or automation above it in the `made_by` chain.
An agent cannot edit, pause, resume or delete itself. `made_by` records `user:HANDLE`,
`agent:NAME`, `chat:…` or `automation:NAME`; a person's own agents are not counted. Deleting a
maker passes what it made to its own maker. A hub admin or the server's owner is not bound.

### Sessions and the dispatcher

`udl serve` runs the **dispatcher**: one loop per enabled agent. A loop takes the agent's next queued
task, prepares the worktree, starts or resumes a session and sends it a turn, and streams what the
harness says into the session's **transcript** (`orch.session.event`, and `udl orch agents session`).

A session is told udl's rules, then the project's, then the agent's brief, and then which task it is
on; it reads the task itself with `orch_my_task`. A turn still on its task is **nudged** — "say where
it is, and carry on" — and a task still going after `max_nudges` nudges is `blocked` ("agent
stalled"). One nudge is sent per tick or event, so a stalled agent is blocked after about
`max_nudges` ticks. A task that moved on (`ready`, `blocked`, `merged`, `moved`) ends that session's
business.

Agents are read as they change: one made, enabled or resumed while udl runs is dispatched without a
restart. One agent waiting on its harness never holds up another.

### Readiness

A pull may be merged when all of these hold, and `udl orch readiness --key 12.1` says which does not:

- it is not a draft, and GitHub says it merges cleanly;
- every check on its head concluded `success`, `neutral` or `skipped`;
- the review bot's latest comment is about this head and has nothing open (an "approve" line never
  overrides an open item);
- every task it needs is merged or done;
- its manager's OK, where that manager has the `review` power, is for this head;
- the task is not on hold.

A held task is ready but not merged: built now, merged later.

A repository may want every **review thread** closed before a pull merges, and GitHub then only says
"blocked". Readiness names the open ones: "GitHub says it is blocked: 2 review threads are open
(`src/a.py:12`, `web/b.tsx:40`)". Ready to merge shows each under its pull, with who said what, what
was answered, and **Close**; `udl orch close-thread --key 12.1 --thread <id>` is the same. A thread
nobody answered is closed only with a few words on what became of it (`--reply`), which are written
in it first. Whoever may merge the pull may close its threads. A repository that doesn't ask for
closed threads isn't held up by them.

When a failed required check says the bot may not create pull requests, readiness names udl's own
app bot (`<slug>[bot]`) in `allowed_bots`; add `allowed_bots: '<slug>[bot]'` under
`jobs.<job>.steps[].with` in the workflow on GitHub.

### Merging

`udl orch merge --key 12.1 --confirm yelrom0/udl#42` merges a ready pull, and only a ready one: readiness is
checked again for the head being merged, so a pull that moved since it was found ready is refused
rather than merged blind. `udl orch merge-list` is what is ready, with each pull's head, and
`udl orch promotion` and `udl orch promote` take a merged task on through a project's promotion
branches (`rc`, then `main`).

Who merges is the project's policy: `human` (it waits on Ready to merge), `agent` (the task's own
agent merges it), or **auto merge** — a project's switch, with a **merger**: an agent of role
`reviewer` or `manager` that merges the project's ready pulls after its own review. Auto merge and
its merger are set by a person alone, through `udl orch projects auto-merge`, since a model that
could turn it on could give itself the merge.

### Questions, and what only a person can do

An agent that cannot go on has two ways to say so: `orch_ask` for a question it needs answered, and
`orch_block` for a task that is not its to settle. A question goes to its manager when the manager
has the `answer` power, and up to the humans when not; one nobody answers is escalated and, at its
limit, closed. The answer is delivered into the session that asked, which carries on.

A question's `to` and a to-do's `assignee` say who it is for, in the same words:

| Address | Who it is for |
| --- | --- |
| `humans` (or nothing) | Anyone who may answer questions, or for a to-do, who may write in the project |
| `user:<name>` | That person |
| `agent:<name>` (or the bare name) | That agent, which is told of it with its next turn |
| `role:<name>` | Everyone with that role: `member`, or a custom one where it applies to the project |
| `group:<name>` | Every person and agent in the group; once one of them has seen to it, it is done for all |

Only those it is for see it, and whoever asked; an owner or admin of the workspace sees the rest
under **All** on Q&A and To action. They are also the ones who may answer or finish it, whatever
else their role allows. To anyone else it is not there: a task that waits on it says "a question to
somebody else". The answer, once given, is a note on the task, which everyone who reads the task
reads. When the person, agent, role or group is gone, it is for anyone again, and says so.

```sh
udl orch list-questions                     # what is asked, and who it waits on
udl orch list-questions --who me            # only what is asked of you
udl orch ask --task 12.3 --title "Which floor?" --to group:floor
udl orch answer --key 12 --answer "Use the CSV."  # answer it, and wake the agent
udl orch inbox                              # everything that waits on a person
```

An **action** is the other way: `udl orch set-action` puts something only its `assignee` can do on To
action (a sign-in, a token, a decision), and `udl orch finish-action` and `udl orch drop-action`
close it.

### Chats

`udl orch chat` is the person's own harness, as themselves: it can do what that harness can do in a
terminal, and through udl's MCP what the person may do. What the harness asks before it acts (Allow
once, Allow for this chat, Deny) appears in the chat, and udl answers it; udl never passes a flag that
skips the harness's permissions. A chat's token ends with the chat, and an untouched chat's token ends
after `chat_idle` hours. In the web UI the chat is the sidebar on every page.

A chat that asks also waits at your bell, in every workspace you have open: a click opens it beside
the page. Only the person whose chat it is is told. What nobody answers within
`chat_permission_minutes` is refused.

### Hosts

Agents run on `local` and on hosts reached over SSH (see [Hosts](../README.md#hosts)). Each host's
health is read by the dispatcher every `check_minutes`, and an open issue holds new turns and gates on
that host until it clears: `udl orch hosts health` says what it found.

## A walkthrough

From a plan file to a merged pull request. This is udl's own repository, worked by two agents and a
manager; a smaller project is the same, with fewer rows.

### 1. What it needs

The dispatcher needs an API key (it is how an agent calls udl), and the settings below are the ones
worth setting before anything else (see [Settings](#settings) for all of them). The key is compared
against what the agent sends, byte for byte, so it is written here as a long random string and not
as an `op://` reference: the API's own key is read from the file, not from the secret store.

```toml
[api]
api_key = "<a long random string>"   # the key an agent sends; not a reference (see above)

[apps.orch]
max_agents_running = 2              # two agents mid-turn at once
gate_minutes = 60                   # one push's gate run gets an hour

[apps.orch.health]
on_breach = "act_and_tell"          # hold the host, and say why
```

### 2. Connect what it uses

```sh
udl secrets onepassword login                       # a service account token, for op:// references

# GitHub: create udl's own GitHub App in the browser, under Settings → Accounts → GitHub →
# "Create an app for udl", then choose the repos it may use. A GitHub App reaches only the
# repos chosen for it, and udl renews its access itself, an hour at a time; the app's private
# key goes into the secret store. A personal token stays possible:
# A token or key given as an op:// reference is read when it is used, and udl keeps only the
# reference (never the secret). --tokens-stdin reads the tokens as one JSON object:
printf '{"token": "op://udl/GitHub/credential"}' | \
  udl accounts add github work -O repos=yelrom0/udl --tokens-stdin

# One connection per agent's key, named as the prefix of the agent's model: the connection
# `openrouter-ds-a` is the key of the agent whose model is `openrouter-ds-a/deepseek-v4.1-flash-1214`
# (that name is how udl finds which key is whose, so each agent's usage and limits are its own).
# --api-key asks for the key hidden: paste its op:// reference.
udl ai providers set openrouter-ds-a --plugin openrouter --api-key

udl hosts list                                      # `local` is always there; SSH hosts are added here
udl orch runners                                    # which harnesses each host has, and how they are
```

For a GitHub account, Settings → Accounts → GitHub → **Signing key** makes a signing key that udl
keeps in the secret store. It can only sign commits, nothing else. Add its public half on GitHub
under Settings → SSH and GPG keys → New SSH key, choosing **Signing Key** as the key type (not
"Authentication Key"); commits then show as **Verified** on GitHub when the committer's address is
one of that account's. Set `sign_commits` on a repository (`true` or `false`) to choose whether udl
signs that repository's pushed commits; it is on by default when the account has a key. When
it signs, udl sets `extensions.worktreeConfig = true` in the checkout's shared config and turns
`commit.gpgsign` off in the task's worktree only, so the person's own checkout keeps its setting.

An `op://` reference needs a vault udl may read: `[secrets.onepassword] vaults`.

A runner that is not installed or not signed in says so: `udl orch runners install local claude-code`,
then `udl orch runners login local claude-code` (the sign-in link it prints is the harness's own; udl
never sees the token).

### 3. The project, and its repo

```sh
udl orch projects set --name udl --title udl --merge human --review-bot 'claude[bot]'
udl orch repos set --project udl --name udl --github yelrom0/udl --account github:work \
  --base-branch main --gate '["make", "check"]' \
  --checks '{"e2e": ["make", "e2e"]}' \
  --checkouts '{"local": "~/Documents/code/udl"}'
```

The ground rules are `--rules` (markdown), and so is each agent's `--brief`. udl's own are its
`AGENTS.md` and each agent's queue brief.

### 4. Import the plan

`udl orch import` reads the markdown tracker udl used before it had a database: a phase is a feature,
each `- [ ]` line under it a task, and the prose under a task its spec.

```markdown
## Progress tracker

- [ ] **Phase 12: Reports**
  - [ ] 12.1 A CSV export of the reports
    - The reports page gets a **Download CSV** button, which downloads what the page shows.
  - [ ] 12.2 A weekly email of the numbers
    - Monday morning, the numbers as an email to the people who asked for them.
```

```sh
udl orch import planning.md --dry-run      # what it would make, and nothing written
udl orch import planning.md --project udl
```

A phase is a feature, and the tasks under it are its tasks; a task's spec is the list under its line.
A card — a bold line, `**12.2 A weekly email of the numbers** · needs 12.1 · size M` — says what a
task needs and its size, and the prose under the card is its spec. A line's mark is the state it
starts in, and a key already imported is updated, not duplicated.

### 5. The agents

```sh
udl orch agents set --name claude --runner claude-code --host local --role manager \
  --manages '{"assign": true, "answer": true, "review": true, "plan": true}' \
  --brief "You supervise the implementers, review what they finish, and merge what is green."

udl orch agents set --name deepseek-a --runner opencode --model 'deepseek/deepseek-v4.1-flash-1017' \
  --host local --role implementer --manager claude \
  --brief "You build what you are given, test-first, and say when it is ready."
```

A runner's own options (its model, its permissions) are `--runner-options`, and a secret in them is a
reference, never the value.

### 6. Give a task to an agent

```sh
udl orch queue add 12.1 --agent deepseek-a
udl orch queue show deepseek-a        # that agent's queue, in order
```

On the web this is a drag on the board; behind it is the same operation.

### 7. What happens then

The dispatcher takes the task: a worktree on the agent's host, a session, the task's spec and the
project's rules. The agent writes its test first, runs its gate, pushes with `orch_push` (the branch,
the pull request, and the gate's result), follows the pull's checks with `orch_pr_status`, and says
`orch_ready` when it is green. Readiness is then what decides: the checks, the review bot's verdict
on this head, the tasks it needed, and its manager's review. A pull found ready publishes
`orch.task.ready`, and it is on Ready to merge.

A repo's named checks run with `orch_run_checks` (`--check e2e`): in the task's worktree, as a gate
job with the same caps and lane as a push's gate, and only by the task's own agent or someone with
`orch.write`. A push whose head already has a passed `gate` job on the same host and base uses that
result instead of running the gate again; any other check never counts as the gate.

```sh
udl orch inbox                    # Ready to merge: 12.1 — yelrom0/udl#42
udl orch readiness --key 12.1     # ready, or the first thing in its way
udl orch agents session 6f3a1c2e  # what it said, in order (a session's id, from the agent's page)
```

### Several tasks at once, and what waits

An agent keeps up to `max_open_tasks` tasks in progress at the same time (3 by default, at most
10; change it per agent with `udl orch agents set --name <agent> --max-open-tasks <n>`). Its
other queued tasks wait on its queue; a task that is waiting for something does not stop the
others from running. An agent is idle only when its open tasks are at that limit or its queue is
empty.

```sh
udl orch agents                    # every agent, with its open tasks and what each waits for
udl orch agents show deepseek-a    # one agent, the same
```

`udl orch agents` and `udl orch agents show` print each open task with `state` (`working`,
`waiting` or `set_aside`) and `waits_for` — what it is waiting for, and `since` when that began:

- `tests`: its gate or named check job (queued or running); the job's id is on the row.
- `ci`: the pull's GitHub checks are still running.
- `bot`: the pull's review bot has not given its verdict on this head yet.
- `manager`: a manager's review is needed.
- `answer`: a question is waiting for a person's answer (or the session failed and needs one).
- `limit`: the agent ran out of its usage allowance until the reset.

`set_aside` is not a wait: the agent put the task aside until something changes (a new message,
a check finishing). On the web the agent's page shows the same list, and the task's page has a
**Tests here** section: its gate and check jobs newest first, in words (`Waiting its turn`,
`Running`, `Passed`, `Failed`, `Stopped`, `Voided`), when each was queued and ended in the
reader's own time zone, why it ended (`why`), and the end of its output — only the newest ended
job's output is read by itself, the rest when **Show output** is clicked. A host's card on the
Machines page shows the jobs waiting and running there in their order (running first, then the
queue), with a **Stop** button each, and reads again on gate and host events. When more than two
jobs wait, `udl orch agents` says so and points at `gates_per_host` (1 by default) as the setting
that lets a host run more than one at once.

### 8. Merge it

```sh
udl orch merge-list                                   # what is ready, and each pull's head
udl orch merge --key 12.1 --confirm yelrom0/udl#42 \
    --sha 4f1c2ab                                     # a person's merge (or the merger's)
```

A task that is still open, queued or in progress becomes ready and merged once GitHub has merged its
pull. One that is blocked, cancelled or moved is refused before anything is asked of GitHub: move it
back to work first. `--repo` of `udl orch tasks set` takes a repo's short name or its name on
GitHub (`yelrom0/udl`), and refuses one the project doesn't have.

The merge publishes `orch.task.merged`, takes the worktree away when the session ends, and moves the
next task that needed it a step closer. A task merged into a promotion branch waits there for
`udl orch promote --tasks 12.1`.

### 9. The web

```sh
udl serve
udl web open                        # pair this machine's browser and open the dashboard
```

`http://127.0.0.1:8000/ui` is the shell: the board (a drag is an assignment), the inbox, the agents
with their transcripts, the chat sidebar, and the progress page — the burn-up of merged points, the
forecast, and the hours a point has really taken. Questions and to-dos have an icon in the header and
a page of their own each (Q&A and To action). The bell and the inbox have the rest: pulls ready to
merge, answers to what you asked, and your chats that ask for permission. The progress page's Tasks
card counts every task the reader may see, by state, and `udl orch progress` prints the same in one
line.

A browser is paired once, with a one-time link: `udl web open` does it for this machine's browser
with no API key typed (the link goes through a 0600 file, never the command line). For another
device, run `udl web pair` on udl's machine and open the link it prints on that device. A pairing
works once and for five minutes (`[web] pairing_minutes`); the session it gives lasts
`[web] session_hours` (30 days by default), is kept in the database so a restart of `udl serve`
does not sign anyone out, and slides while it is used. `udl web browsers` lists paired browsers
and `udl web forget <id>` ends one.

## Agents on another host

An agent whose `--host` is an SSH host runs there: its worktree is made there, its harness runs
there, and its session calls back to the hub's `/mcp`. Its runner's HTTP API (OpenCode's, for one) is
reached through an SSH port forward, so nothing is exposed on the network, and a harness's memory cap
is that host's own (`udl orch runners` reports it). A host with an open health issue gets no new turn
and no new gate until it clears.

## Events

Every change is an event, so a subscription or an action can answer it:

| Event | When |
| --- | --- |
| `orch.task.changed`, `orch.task.blocked`, `orch.task.ready`, `orch.task.merged` | A task moved, was blocked, was found ready, was merged |
| `orch.question.asked`, `orch.question.answered`, `orch.question.closed`, `orch.question.reopened` | An agent asked, an answer was given, a question was closed, and an answer was taken back |
| `orch.session.started`, `orch.session.event`, `orch.session.ended`, `orch.session.failed` | A session's turn |
| `orch.agent.changed`, `orch.agent.idle`, `orch.agent.limited` | An agent was made or paused, went idle, ran out of quota |
| `orch.chat.started`, `orch.chat.event`, `orch.chat.permission`, `orch.chat.answered`, `orch.chat.ended`, `orch.chat.failed` | A chat, and what its harness asked |
| `orch.host.unhealthy`, `orch.host.healthy` | A host's health changed |
| `orch.action.needed`, `orch.action.finished`, `orch.action.dropped`, `orch.action.reopened`, `orch.link.changed`, `orch.project.changed`, `orch.checkout.behind`, `orch.usage.low`, `orch.usage.out` | The rest: what a person has to do (and has done, dropped or opened again), and what udl noticed |
| `orch.report.written` | A supervisor wrote a report (its id, project and author; not its text) |

An event of a question, a to-do or a chat reaches, in the events list and the live stream, only those
who may see the item itself. Subscriptions hear every event: they are the workspace's own.

```sh
udl events list --type orch.task.ready   # what udl published, newest first
udl subs set notify --on orch.task.ready --action notify
```

## Settings

`[apps.orch]` holds the orchestrator's settings; `[apps.orch.health]` what counts as a host in
trouble.

| Setting | Default | What it does |
| --- | --- | --- |
| `max_agents_running` | 4 | How many agents may be mid-turn at once |
| `gate_minutes` | 60 | How long one gate or check run gets before it is stopped |
| `wait_minutes` | 60 | How long `udl orch pr-status --wait` holds |
| `gates_per_host` | 1 | How many gate runs one host does at once |
| `tests_per_agent` | 2 | How many test runs one agent may have running at once |
| `test_quiet_minutes` | 10 | How long a test run may use under 1 % of a core before the reaper ends it |
| `gate_memory` | 4 GiB | A gate's memory cap (`null`: none) |
| `session_memory` | 20 GiB | One agent turn's memory cap (`null`: none) |
| `session_days` | 30 | How long a session's transcript is kept |
| `chat_idle` | 24 | Hours a chat's token keeps working, untouched |
| `chat_permission_minutes` | 10 | How long a chat's harness waits for a person's answer |
| `poll_seconds` | 20 | How often `orch_pr_status`'s wait looks at the pull |
| `hub_url` | none | Where agents on other hosts reach udl's MCP server (file-only) |
| `deny` | udl's list | Commands a session's harness must refuse (file-only) |
| `allowances` | `{}` | A per-account free allowance, keyed `provider:model-glob` |

`[apps.orch.health]`:

| Setting | Default | What it does |
| --- | --- | --- |
| `memory_min` | 2 GiB | The memory a host needs available |
| `swap_max_ratio` | 0.9 | How much of a host's swap may be in use |
| `disk_min` | 10 GiB | The space every disk udl uses needs free |
| `btrfs_unallocated_min` | 1 GiB | The space a btrfs disk must be able to allocate |
| `btrfs_metadata_max_ratio` | 0.9 | How much of a btrfs disk's metadata may be used |
| `io_pressure_max` | 40 | `/proc/pressure/io`'s `some avg60` a host may reach, in percent |
| `check_minutes` | 10 | How often the dispatcher reads the hosts |
| `on_breach` | `act_and_tell` | `act`, `tell`, or both: hold the host, and say why |

A task's `max_nudges` is not one of these: it belongs to an agent, so it is `udl orch agents set
--name deepseek-a --max-nudges 5`.

A setting is udl's config, so it is `udl plugins configure orch -O KEY=VALUE` when udl is running:
`udl plugins settings orch` shows them all, and `udl plugins configure orch -O max_agents_running=6`
changes one without a restart.
