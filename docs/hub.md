# Running a hub

The hub is one `udl` container and a PostgreSQL container, from `deploy/compose.yaml`. The hub's
own database is schema `hub`; each workspace's is `ws_<name>` in the same PostgreSQL database,
`udl` (user `udl`).

## First run

From a checkout of udl:

```sh
cd deploy
cp config.example.toml config.toml
cp env.example env
cp postgres.env.example postgres.env
chmod 600 env postgres.env
```

Edit `config.toml` to set `[hub] public_url` to the URL people and devices use (for example
`https://hub.example.com`; the default is `http://localhost:8765`). It holds nothing secret.
Make it readable by uid `10001` (the image's user), for example `chmod 644 config.toml`.

Fill in the values, for example with `openssl rand -hex 32` (a `$` in an env file is read by
Compose as a variable, so use plain hexadecimal values):

- `UDL_API__API_KEY` in `env`: a long random string, sent in the `X-API-Key` header and used to
  sign in to the web UI. Only the udl service reads this file;
- `PGPASSWORD` in `postgres.env`: the PostgreSQL user's password. It is not in `config.toml` or
  the database URLs. Both services read it: udl connects with it, and PostgreSQL's entrypoint
  uses it as the database user's password before unsetting it.

Then create the hub database and the default workspace, and start the containers:

```sh
docker compose run --rm udl hub init
docker compose up -d
```

The web UI is at `http://127.0.0.1:8765/ui/` on the machine running the hub (or at the
`public_url` behind a reverse proxy; see [docs/proxy.md](proxy.md)). Check readiness with
`curl http://127.0.0.1:8765/readyz`, and check each workspace's runtime with
`docker compose exec udl udl hub status`.

The hub publishes only `127.0.0.1:8765`; PostgreSQL publishes no port. Put a reverse proxy in
front to serve other machines.

The default workspace has `local = false`: a hub's workspaces run nothing on the hub's machine;
set the same for every workspace you add. A workspace with `local = true` lets only its owners
and admins run programs and write files on the hub's machine: members and guests cannot
download, probe, fetch or save raw downloader options there.

The config and env files can be kept elsewhere with `UDL_CONFIG`, `UDL_ENV_FILE` and
`UDL_POSTGRES_ENV_FILE`, for example
`UDL_CONFIG=/etc/udl/config.toml UDL_ENV_FILE=/etc/udl/env UDL_POSTGRES_ENV_FILE=/etc/udl/postgres.env docker compose ...`.

## Signing a client in

A udl client on another machine signs in through the browser:

```sh
udl login https://hub.example.com
```

udl asks the hub for a device code, prints the address (`/ui/device`) and the code, opens the
browser, and waits until a person allows the program for a workspace. `udl login <url> --token`
asks for a personal access token instead (hidden, or one line from stdin), for scripts.
`udl login` keeps the workspace that was chosen in the browser (or `--workspace <name>` /
`$UDL_WORKSPACE` when given); a personal token with `--token` keeps `default` unless
`--workspace` is given. Later `udl --hub <name>` commands and `udl mcp --hub <name>` use that
workspace, and `-W <name>` (or `--workspace <name>`) overrides it for one command.

The hub's remote MCP authorization server is on by default (`[hub.oauth] enabled = true`) and
needs `[hub] public_url`. A program asking to connect is sent to `/ui/authorize`, where a signed-in
person chooses the workspace and permissions and allows or denies it; `/ui/device` is the device
code page. A person may connect MCP clients in a workspace only with the `mcp.connect` permission:
owners, admins and members have it, guests do not, and the consent page offers only workspaces
where the person has it. A person can see and disconnect connected programs under **Account →
Connected programs**. Set `[hub.oauth] enabled = false` to turn the server off.

## People, roles and signing in

People sign in to the hub's web UI with a passkey or a password and authenticator app; the first
hub admin is invited on the hub's machine with `udl users invite you@example.com --hub-admin`.
Inviting people, workspace roles, sign-in resets and lockouts, personal tokens and connected
programs are in [docs/people.md](people.md).

The web UI shows one workspace at a time. Its name beside the **udl** logo opens a menu of the
workspaces the server says you may open; changing it loads the page in that workspace when the
new workspace has it (a page of one task, question or agent, a panel, or a plugin the workspace
does not have opens the start page) and puts the workspace in the address (`/ui/w/<workspace>/…`).
Every request the page makes names the workspace in `X-UDL-Workspace`, and its live streams carry
`?workspace=<workspace>`; no other route takes that query, and a header and a different
`?workspace=` together are refused. A plain `/ui/…` address opens the workspace you chose last in
this browser, else `default`, else the first you are a member of; only the menu remembers that
choice, not a link somebody sends you. What the browser keeps per item (open chats, folded
sections, panels) is kept per workspace, with what was there before counting as `default`'s.

### Renaming a workspace

A hub starts with the workspace `default`. A hub admin can rename it, and any other, on the
**Hub** page, or with:

```sh
udl workspaces rename default personal
```

Nothing is moved: the workspace keeps its database, secrets and settings (also those under
`[hub.workspaces.default]`; a table under the new name is used instead once there is one), and its
members, groups, rules, tokens and connected programs follow it. Its old name still leads to it, in
web addresses, MCP addresses (`/w/default/mcp`), saved logins and requests that name no workspace.
That is why no other workspace can be given the old name. If a rename stops halfway, run it again.

What a browser keeps per item starts afresh under the new name.

## The image

The image is built, checked and published after every merge into `main`, on every `v*` version
tag, and by hand on `main`:

```sh
gh workflow run image.yml --ref main
```

A new image changes no server until it is deployed there (for example `docker compose pull udl &&
docker compose up -d udl`).

The compose file uses `${UDL_IMAGE:-ghcr.io/yelrom0/udl:latest}`. To pin an exact commit, set
`UDL_IMAGE=ghcr.io/yelrom0/udl:<full commit SHA>` in the environment or an operator override
file. Every published commit gets its full SHA tag; a version tag also gets its version tag
(even when the commit was already published), and those tags never change. Only a run on `main`
moves `latest`, and only when the commit is `main`'s newest at push time: a tag run, an older
commit, or a version tag for one gets its full SHA (and version) without moving `latest`. A
commit already in the registry is not built or pushed again; if it is `main`'s newest and
`latest` points elsewhere, `latest` is moved to it. A version tag that already points to a
different digest fails the run.

One publishing run at a time per branch or tag, and runs for the same commit are serialised too,
so a merge and a tag made for it cannot publish it twice. A running publish is never cancelled.
GitHub keeps only the newest waiting run, so when several merges happen quickly a middle merge
may get no image of its own: start one by hand on `main` (`gh workflow run image.yml --ref main`),
or pin a newer commit.

The image has no browser: the fetcher says plainly if asked to read a page in the browser (it
needs Playwright, udl's browser extra, which is not in the image).

## Agents on another computer

The image includes the SSH client (`ssh` and `ssh-keygen`), so a hub running from it can run
agents on another computer over SSH (see [Agents on another host](orchestrator.md#agents-on-another-host)).
The client's keys, settings and known hosts are under `/data/.ssh`, inside the `udl-data` volume.
Nothing in this section uses a real name or address: replace `buildbox` and
`buildbox.example.com` with your computer's.

Make a key in the container; the private key never leaves it:

```sh
docker compose exec udl mkdir -p /data/.ssh
docker compose exec udl chmod 700 /data/.ssh
docker compose exec udl ssh-keygen -t ed25519 -f /data/.ssh/id_ed25519
```

Add the public key (`/data/.ssh/id_ed25519.pub` in the container) to the other computer's account
for agents. Give that account only what an agent needs: key sign-in, a folder to work in, `git`,
and the harnesses the project uses (for example `claude` or `opencode`). It does not need udl, root
or a password login. Add an entry for it to `/data/.ssh/config` in the container:

```
Host buildbox
  HostName buildbox.example.com
  User udl
  IdentityFile /data/.ssh/id_ed25519
```

Set `hub_url` under `[apps.orch]` in `config.toml` to where agents on that computer reach the hub's
MCP server (for example `https://hub.example.com`), and set `local = true` for the workspace in
`[hub.workspaces.<name>]`: the host commands run on the hub's machine, and a workspace allows that
only when `local = true`. Then tell udl about the host and check it:

```toml
[apps.orch]
hub_url = "https://hub.example.com"

[hub.workspaces.default]
local = true
```

```sh
docker compose exec udl udl hosts set --host '{"name": "buildbox", "transport": "ssh", "ssh": "buildbox", "work_dir": "/srv/udl/work"}'
docker compose exec udl udl hosts check buildbox
```

`udl hosts check` says whether it could reach the host, what system it runs, and which of `git`,
`gh`, `claude` and `opencode` are installed there. When it recognises the cause, it names it: no
`ssh` program on the hub's machine, the name is not in `/data/.ssh/config`, or the host refused
the key. Otherwise it shows what ssh said.

## Data, backups and restores

Two named volumes hold the state:

- `udl-data` at `/data`: the config file is mounted read-only at `/data/udl/config.toml`, and
  the secret store is `/data/udl/secrets.json`. The image itself holds `/data/udl`, owned by
  uid/gid `10001`, so a new volume starts with the right owner. The uid is fixed and must never
  change: a restored file keeps the number it had.
- `postgres-data` at `/var/lib/postgresql`: PostgreSQL 18's data directory.

PostgreSQL's own socket is open without a password inside its container (the image's default),
so a dump or restore runs there with `docker compose exec postgres`, for example:

```sh
docker compose exec postgres psql -U udl -d udl -c 'select 1'
```

To restore the secret store (mode `0600`) into a container that has been created but not yet
started:

```sh
docker compose create
tar --owner=10001 --group=10001 --mode=600 -cf - -C /path/to secrets.json |
  docker cp -a - "$(docker compose ps -aq udl):/data/udl"
docker compose up -d
```

The tar stream keeps the file's owner and mode, and the `/data/udl` folder in the image lets a
new volume receive it before the first start.
