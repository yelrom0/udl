#!/usr/bin/env bash
# Builds the image and runs it with deploy/compose.yaml, checking the deployment contract.
# Uses its own compose project name, image tag, temp files and a free loopback port, and removes
# only what it made. Run with `make image-check`.
set -euo pipefail

cd "$(dirname "$0")/.."
ROOT=$PWD

PROJECT="udl-image-check-$$-$(date +%s)"
EXTERNAL_IMAGE=${UDL_CHECK_IMAGE:-}
if [ -n "$EXTERNAL_IMAGE" ]; then
	IMAGE=$EXTERNAL_IMAGE
else
	IMAGE="udl-image-check:${PROJECT}"
fi
SSH_IMAGE="udl-ssh-check:${PROJECT}"
TMP=$(mktemp -d "${TMPDIR:-/tmp}/udl-image-check.XXXXXX")

fail() {
	echo "image-check: $*" >&2
	exit 1
}

has() {
	local needle=$1 haystack=$2 status=0
	grep -Fq -- "$needle" <<<"$haystack" || status=$?
	if [ "$status" -gt 1 ]; then
		fail "grep failed while searching for a secret or setting"
	fi
	return "$status"
}

compose() {
	local files=(-f "$TMP/compose.yaml")
	if [ -f "$TMP/ssh.yaml" ]; then
		files+=(-f "$TMP/ssh.yaml")
	fi
	docker compose -p "$PROJECT" "${files[@]}" "$@"
}

cleanup() {
	local code=$?
	trap - EXIT INT TERM
	if [ -n "${TMP:-}" ] && [ -f "$TMP/compose.yaml" ]; then
		compose down -v --remove-orphans >/dev/null 2>&1 || true
	fi
	if [ -z "${EXTERNAL_IMAGE:-}" ] && [ -n "${IMAGE:-}" ]; then
		docker image rm -f "$IMAGE" >/dev/null 2>&1 || true
	fi
	if [ -n "${SSH_IMAGE:-}" ]; then
		docker image rm -f "$SSH_IMAGE" >/dev/null 2>&1 || true
	fi
	if [ -n "${TMP:-}" ]; then
		rm -rf "$TMP"
	fi
	exit "$code"
}
trap cleanup EXIT INT TERM

# One build at a time on this machine.
if command -v flock >/dev/null 2>&1; then
	exec 9>"${TMPDIR:-/tmp}/udl-image-check.lock"
	flock 9
fi

if [ -n "$EXTERNAL_IMAGE" ]; then
	echo "image-check: checking $IMAGE"
else
	echo "image-check: building $IMAGE"
	REVISION=$(git -C "$ROOT" rev-parse HEAD 2>/dev/null || echo unknown)
	docker build -t "$IMAGE" --build-arg UDL_REVISION="$REVISION" -f Containerfile "$ROOT"
fi

source_label=$(docker inspect --format '{{index .Config.Labels "org.opencontainers.image.source"}}' "$IMAGE")
[ "$source_label" = "https://github.com/yelrom0/udl" ] ||
	fail "image source label is '$source_label'"
revision_label=$(docker inspect --format '{{index .Config.Labels "org.opencontainers.image.revision"}}' "$IMAGE")
[ -n "$revision_label" ] || fail "image revision label is empty"
if [ -z "$EXTERNAL_IMAGE" ] && [ "$revision_label" != "$REVISION" ]; then
	fail "image revision label is '$revision_label', not '$REVISION'"
fi

PORT=$(python3 - <<'PY'
import socket

with socket.socket() as sock:
    sock.bind(("127.0.0.1", 0))
    print(sock.getsockname()[1])
PY
)
API_KEY=$(python3 - <<'PY'
import secrets

print(secrets.token_urlsafe(32))
PY
)
PG_PASSWORD=$(python3 - <<'PY'
import secrets

print(secrets.token_urlsafe(24))
PY
)

cp deploy/compose.yaml "$TMP/compose.yaml"
cp deploy/config.example.toml "$TMP/config.toml"
printf 'UDL_API__API_KEY=%s\n' "$API_KEY" >"$TMP/env"
printf 'PGPASSWORD=%s\n' "$PG_PASSWORD" >"$TMP/postgres.env"
chmod 600 "$TMP/env" "$TMP/postgres.env"

export UDL_IMAGE="$IMAGE"
export UDL_PORT="$PORT"

# The default compose file publishes udl only on 127.0.0.1:8765 and postgres on no port.
DEFAULT_CONFIG=$(env -u UDL_PORT -u UDL_IMAGE docker compose -f "$TMP/compose.yaml" config)
grep -q 'host_ip: 127.0.0.1' <<<"$DEFAULT_CONFIG" || fail "default port is not loopback-only"
grep -q 'published: "8765"' <<<"$DEFAULT_CONFIG" || fail "default port is not 8765"

# The config and env files can be kept elsewhere with UDL_CONFIG, UDL_ENV_FILE and
# UDL_POSTGRES_ENV_FILE.
OVERRIDE_CONFIG=$(env -u UDL_PORT -u UDL_IMAGE -u UDL_ENV_FILE -u UDL_POSTGRES_ENV_FILE \
	UDL_CONFIG="$TMP/config.toml" UDL_ENV_FILE="$TMP/env" UDL_POSTGRES_ENV_FILE="$TMP/postgres.env" \
	docker compose -f "$ROOT/deploy/compose.yaml" config)
has "$TMP/config.toml" "$OVERRIDE_CONFIG" || fail "UDL_CONFIG did not move the config mount"
has "$API_KEY" "$OVERRIDE_CONFIG" || fail "UDL_ENV_FILE did not move the env file"
has "$PG_PASSWORD" "$OVERRIDE_CONFIG" || fail "UDL_POSTGRES_ENV_FILE did not move the postgres env file"

if grep -Eq '^UDL_API__API_KEY=.+' deploy/env.example; then
	fail "deploy/env.example holds a value"
fi
if grep -Eq '^PGPASSWORD=.+' deploy/postgres.env.example; then
	fail "deploy/postgres.env.example holds a value"
fi
if grep -q '^PGPASSWORD=' deploy/env.example; then
	fail "deploy/env.example names PGPASSWORD"
fi
if grep -q '^UDL_API__API_KEY=' deploy/postgres.env.example; then
	fail "deploy/postgres.env.example names UDL_API__API_KEY"
fi

# A created container (never started yet): restore a file into /data/udl before first start.
compose create
printf "restore probe\n" >"$TMP/probe.txt"
UDL_CONTAINER=$(compose ps -aq udl)
tar --owner=10001 --group=10001 --mode=600 -cf - -C "$TMP" probe.txt |
	docker cp -a - "$UDL_CONTAINER:/data/udl"

# PostgreSQL starts alone, and its own socket needs no password inside its container.
compose up -d postgres
pg_config_env=$(docker inspect --format '{{json .Config.Env}}' "$(compose ps -q postgres)")
if has "$API_KEY" "$pg_config_env" || grep -q 'UDL_API__API_KEY' <<<"$pg_config_env"; then
	fail "postgres's container config has udl's API key in its environment"
fi
for _ in $(seq 1 60); do
	status=$(docker inspect --format '{{.State.Health.Status}}' "$(compose ps -q postgres)" 2>/dev/null || true)
	[ "$status" = "healthy" ] && break
	sleep 1
done
[ "${status:-}" = "healthy" ] || {
	compose logs --no-color postgres || true
	fail "postgres did not become healthy"
}
one=$(compose exec -T postgres env -u PGPASSWORD psql -U udl -d udl -Atc 'select 1' | tr -d '\r')
[ "$one" = "1" ] || fail "postgres socket query answered '$one'"
pg_exec_env=$(compose exec -T postgres sh -c 'tr "\0" "\n" < /proc/self/environ')
if has "$API_KEY" "$pg_exec_env" || grep -q '^UDL_API__API_KEY=' <<<"$pg_exec_env"; then
	fail "a docker compose exec postgres process has udl's API key in its environment"
fi
pg_env=$(compose exec -T --user postgres postgres sh -c 'tr "\0" "\n" < /proc/1/environ')
if grep -q '^UDL_API__API_KEY=' <<<"$pg_env" || grep -q '^PGPASSWORD=' <<<"$pg_env"; then
	fail "postgres's process has udl's API key or password in its environment"
fi

# First run: hub init, then start.
init_out=$(compose run --rm udl hub init 2>&1)
if has "$API_KEY" "$init_out" || has "$PG_PASSWORD" "$init_out"; then
	fail "a secret is in hub init's output"
fi
compose up -d

wait_ready() {
	for _ in $(seq 1 60); do
		if curl -fsS "http://127.0.0.1:$PORT/readyz" >/dev/null 2>&1; then
			return 0
		fi
		sleep 1
	done
	compose logs --no-color || true
	fail "/readyz did not answer 200"
}
check_logs() {
	local logs
	logs=$(compose logs --no-color 2>&1)
	if has "$API_KEY" "$logs" || has "$PG_PASSWORD" "$logs"; then
		fail "a secret is in the logs"
	fi
}
wait_ready
check_logs

# The built web UI is served at /ui/.
ui=$(curl -fsS "http://127.0.0.1:$PORT/ui/")
grep -q 'id="root"' <<<"$ui" || fail "/ui/ did not serve the built shell"

# A call without the key is 401; with it, 200.
code=$(curl -sS -o /dev/null -w '%{http_code}' "http://127.0.0.1:$PORT/ui/generated.json")
[ "$code" = "401" ] || fail "a call without the key answered $code, not 401"
code=$(curl -sS -o /dev/null -w '%{http_code}' -H "X-API-Key: $API_KEY" "http://127.0.0.1:$PORT/ui/generated.json")
[ "$code" = "200" ] || fail "a call with the key answered $code, not 200"

# The process is not root and cannot write to /app.
uid=$(compose exec -T udl id -u | tr -d '\r')
[ "$uid" = "10001" ] || fail "udl runs as uid $uid, not 10001"
if compose exec -T udl sh -c 'touch /app/image-check-write' >/dev/null 2>&1; then
	fail "udl could write to /app"
fi

# The fetcher says plainly that a browser needs Playwright, which is not in the image.
fetch_out=$(compose exec -T udl sh -c 'sed "s/local = false/local = true/" /data/udl/config.toml > /tmp/check.toml && udl --config /tmp/check.toml fetch --via browser --timeout 5 http://127.0.0.1:8765/readyz' 2>&1 || true)
grep -q 'Reading pages' <<<"$fetch_out" && grep -q 'Playwright' <<<"$fetch_out" ||
	fail "the fetcher did not say plainly that a browser needs Playwright: $fetch_out"

# Only 127.0.0.1:<port> is published, and postgres publishes nothing.
bindings=$(docker inspect --format '{{range $p, $conf := .NetworkSettings.Ports}}{{range $conf}}{{.HostIp}} {{.HostPort}}{{"\n"}}{{end}}{{end}}' "$(compose ps -q udl)" | sed '/^$/d')
[ "$bindings" = "127.0.0.1 $PORT" ] || fail "udl publishes '$bindings', not 127.0.0.1 $PORT"
pg_bindings=$(docker inspect --format '{{range $p, $conf := .NetworkSettings.Ports}}{{range $conf}}{{.HostIp}} {{.HostPort}} {{end}}{{end}}' "$(compose ps -q postgres)")
[ -z "$pg_bindings" ] || fail "postgres publishes '$pg_bindings'"

# The restored file kept its owner and mode, and udl reads it.
probe=$(compose exec -T udl stat -c '%u:%g %a' /data/udl/probe.txt | tr -d '\r')
[ "$probe" = "10001:10001 600" ] || fail "restored file is $probe, not 10001:10001 600"
content=$(compose exec -T udl cat /data/udl/probe.txt | tr -d '\r')
[ "$content" = "restore probe" ] || fail "udl could not read the restored file: '$content'"
dir_owner=$(compose exec -T udl stat -c '%u:%g' /data/udl | tr -d '\r')
[ "$dir_owner" = "10001:10001" ] || fail "/data/udl is owned by $dir_owner, not 10001:10001"

# The image can reach another computer over SSH: its key, config and known hosts live under
# /data/.ssh, and a throwaway SSH server beside it (labelled udl-tests) proves the connection,
# a forwarded port and `udl hosts check`.
ssh_v=$(compose exec -T udl sh -c 'ssh -V 2>&1' | tr -d '\r')
has "OpenSSH" "$ssh_v" || fail "the image's ssh -V did not say OpenSSH: $ssh_v"
compose exec -T udl sh -c 'mkdir -p /data/.ssh && chmod 700 /data/.ssh && ssh-keygen -q -t ed25519 -N "" -f /data/.ssh/id_ed25519' >/dev/null
compose exec -T udl sh -c 'cat > /data/.ssh/config && chmod 600 /data/.ssh/config' <<'EOF'
Host example
  HostName ssh
  User udl
  Port 22
  IdentityFile /data/.ssh/id_ed25519
EOF
ssh_g=$(compose exec -T udl ssh -G example | tr -d '\r')
grep -qx 'hostname ssh' <<<"$ssh_g" || fail "ssh -G example did not read /data/.ssh/config (hostname)"
grep -qx 'user udl' <<<"$ssh_g" || fail "ssh -G example did not read /data/.ssh/config (user)"
grep -qx 'identityfile /data/.ssh/id_ed25519' <<<"$ssh_g" ||
	fail "ssh -G example did not read /data/.ssh/config (identityfile)"
ssh_owner=$(compose exec -T udl stat -c '%u:%g %a' /data/.ssh | tr -d '\r')
[ "$ssh_owner" = "10001:10001 700" ] || fail "/data/.ssh is $ssh_owner, not 10001:10001 700"
public=$(compose exec -T udl cat /data/.ssh/id_ed25519.pub | tr -d '\r')
[ -n "$public" ] || fail "ssh-keygen made no public key"
mkdir -p "$TMP/ssh"
printf '%s\n' "$public" >"$TMP/ssh/authorized_keys"
chmod 644 "$TMP/ssh/authorized_keys"
cat >"$TMP/ssh/Dockerfile" <<'EOF'
FROM alpine:3.22@sha256:49340b346798875b5592e5d420241f2f9cfba5f47e62ebb1446a1b34734e898f
RUN apk add --no-cache openssh-server python3 \
    && adduser -D -s /bin/sh udl \
    && passwd -d udl \
    && mkdir -p /run/sshd /home/udl/.ssh /www \
    && chown -R udl:udl /home/udl \
    && chmod 700 /home/udl/.ssh \
    && printf 'udl ssh forward ok\n' > /www/index.html \
    && ssh-keygen -A \
    && printf '%s\n' \
        'Port 22' \
        'HostKey /etc/ssh/ssh_host_ed25519_key' \
        'PermitRootLogin no' \
        'PasswordAuthentication no' \
        'KbdInteractiveAuthentication no' \
        'PubkeyAuthentication yes' \
        'AuthorizedKeysFile /home/udl/.ssh/authorized_keys' \
        'StrictModes no' \
        'AllowTcpForwarding yes' \
        'UseDNS no' \
        'PidFile /run/sshd.pid' \
        > /etc/ssh/sshd_config
COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh
EXPOSE 22
CMD ["/entrypoint.sh"]
EOF
cat >"$TMP/ssh/entrypoint.sh" <<'EOF'
#!/bin/sh
set -eu
python3 -m http.server 8080 --bind 127.0.0.1 --directory /www &
exec /usr/sbin/sshd -D -e -f /etc/ssh/sshd_config
EOF
chmod +x "$TMP/ssh/entrypoint.sh"
docker build -q -t "$SSH_IMAGE" "$TMP/ssh" >/dev/null
export SSH_IMAGE
export SSH_PID=$$
SSH_HOST=$(uname -n)
export SSH_HOST
export SSH_AUTHORIZED_KEYS="$TMP/ssh/authorized_keys"
cat >"$TMP/ssh.yaml" <<'EOF'
services:
  ssh:
    image: ${SSH_IMAGE}
    labels:
      udl-tests: image-check
      udl-tests.pid: "${SSH_PID}"
      udl-tests.host: "${SSH_HOST}"
    volumes:
      - ${SSH_AUTHORIZED_KEYS}:/home/udl/.ssh/authorized_keys:ro
EOF
compose up -d ssh
for _ in $(seq 1 30); do
	if compose exec -T udl ssh -o BatchMode=yes -o ConnectTimeout=1 -o StrictHostKeyChecking=accept-new example true >/dev/null 2>&1; then
		break
	fi
	sleep 1
done
compose exec -T udl sh -c 'sed "s/local = false/local = true/" /data/udl/config.toml > /tmp/hosts-check.toml'
compose exec -T udl udl --config /tmp/hosts-check.toml hosts set \
	--host '{"name": "example", "transport": "ssh", "ssh": "example", "work_dir": "/srv/udl/work"}' >/dev/null
check_out=$(compose exec -T udl udl --config /tmp/hosts-check.toml hosts check example 2>&1)
grep -qE 'Works[[:space:]]+yes' <<<"$check_out" || fail "udl hosts check example failed: $check_out"
grep -q 'System' <<<"$check_out" || fail "udl hosts check example did not say the system: $check_out"
compose exec -T udl test -s /data/.ssh/known_hosts || fail "the host key was not kept in /data/.ssh/known_hosts"
forward_out=$(compose exec -T udl python - <<'PY'
import asyncio
import urllib.request

from udl.hosts import Host, HostTransport
from udl.hosts.shell import shell_for


async def main() -> None:
    host = Host(
        name="example",
        transport=HostTransport.SSH,
        ssh="example",
        work_dir="/srv/udl/work",
    )
    async with shell_for(host).forward(8080) as url:
        with urllib.request.urlopen(f"{url}/", timeout=10) as answer:
            body = answer.read().decode()
        assert "udl ssh forward ok" in body, body
        print("forward ok")


asyncio.run(main())
PY
) || fail "the SSH port forward did not reach the server: $forward_out"
has "forward ok" "$forward_out" || fail "the SSH port forward said '$forward_out'"

# git works as udl's user under a read-only root, and appgit pushes over HTTPS to a local
# server with a certificate trusted through GIT_SSL_CAINFO. Only /data and /tmp are writable.
git_out=$(docker run --rm -i --read-only --tmpfs /tmp --user 10001:10001 \
	--entrypoint python "$IMAGE" - <"$ROOT/scripts/image-check-git.py" 2>&1) ||
	fail "the image's git check failed: $git_out"
has "git push ok" "$git_out" || fail "the image's git check said '$git_out'"

# A record survives docker compose down && up.
curl -fsS -X PUT -H "X-API-Key: $API_KEY" -H 'Content-Type: application/json' \
	-d '{"tool":"yt-dlp"}' "http://127.0.0.1:$PORT/sites/example.com/strategies" >/dev/null
curl -fsS -H "X-API-Key: $API_KEY" "http://127.0.0.1:$PORT/sites/example.com" | grep -q 'example.com' ||
	fail "the record was not stored"
compose down
compose up -d
wait_ready
curl -fsS -H "X-API-Key: $API_KEY" "http://127.0.0.1:$PORT/sites/example.com" | grep -q 'example.com' ||
	fail "the record was lost across down && up"
ssh_kept=$(compose exec -T udl sh -c 'for f in config id_ed25519 known_hosts; do test -s /data/.ssh/$f || exit 1; done; echo kept' | tr -d '\r')
[ "$ssh_kept" = "kept" ] || fail "the SSH settings were lost across down && up"

# A normal stop ends cleanly (exit 0) within stop_grace_period.
compose stop udl
stop_code=$(docker inspect --format '{{.State.ExitCode}}' "$(compose ps -aq udl)")
[ "$stop_code" = "0" ] || fail "udl stop exited $stop_code"
compose up -d
wait_ready

# Neither secret is in a container's command, the image's history or the logs.
for container in "$(compose ps -q udl)" "$(compose ps -q postgres)"; do
	inspect_cmd=$(docker inspect --format '{{json .Config.Cmd}} {{json .Config.Entrypoint}} {{json .Args}} {{json .Path}}' "$container")
	if has "$API_KEY" "$inspect_cmd" || has "$PG_PASSWORD" "$inspect_cmd"; then
		fail "a secret is in a container command"
	fi
done
history=$(docker history --no-trunc --format '{{.CreatedBy}}' "$IMAGE")
if has "$API_KEY" "$history" || has "$PG_PASSWORD" "$history"; then
	fail "a secret is in the image history"
fi
check_logs

echo "image-check: passed"
