"""62.2: udl pushes and fetches through its GitHub App's own bare repo and bundles."""

from __future__ import annotations

import base64
import os
import subprocess
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

import pytest

from udl.errors import NotAllowed
from udl.hosts.shell import Host, LocalShell
from udl.plugins.apps.orch import appgit

TOKEN = "ghs_secret_app_token"


def _git(cwd: Path, *args: str) -> str:
    done = subprocess.run(
        ["git", *args],
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    )
    return done.stdout.strip()


class _GitServer:
    """A real smart-HTTP git server in front of `git http-backend`, with Basic auth."""

    def __init__(self, root: Path, token: str = TOKEN) -> None:
        self.root = root
        self.token = token
        self.seen_auth: list[str] = []
        self.hold_receive = False
        self.discard_receive = False
        self.holding = threading.Event()
        self.proceed = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args: object) -> None:
                return

            def _handle(self) -> None:
                if (
                    server.hold_receive
                    and self.command == "POST"
                    and self.path.endswith("git-receive-pack")
                ):
                    server.holding.set()
                    server.proceed.wait(timeout=15)
                    if server.discard_receive:
                        self.send_response(500)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                auth = self.headers.get("Authorization", "")
                server.seen_auth.append(auth)
                expected = (
                    "Basic " + base64.b64encode(f"x-access-token:{server.token}".encode()).decode()
                )
                if auth != expected:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="git"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
                    parts: list[bytes] = []
                    while True:
                        line = self.rfile.readline().strip()
                        if not line:
                            break
                        size = int(line.split(b";", 1)[0], 16)
                        if size == 0:
                            self.rfile.readline()
                            break
                        parts.append(self.rfile.read(size))
                        self.rfile.read(2)
                    body = b"".join(parts)
                else:
                    length = int(self.headers.get("Content-Length", "0") or 0)
                    body = self.rfile.read(length) if length else b""
                encoding = self.headers.get("Content-Encoding", "")
                env = {
                    **os.environ,
                    "GIT_PROJECT_ROOT": str(server.root),
                    "GIT_HTTP_EXPORT_ALL": "1",
                    "PATH_INFO": self.path.split("?", 1)[0],
                    "QUERY_STRING": self.path.split("?", 1)[1] if "?" in self.path else "",
                    "REQUEST_METHOD": self.command,
                    "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                    "CONTENT_LENGTH": str(len(body)),
                    "REMOTE_USER": "x-access-token",
                }
                if encoding:
                    env["HTTP_CONTENT_ENCODING"] = encoding
                if self.headers.get("Git-Protocol"):
                    env["GIT_PROTOCOL"] = self.headers["Git-Protocol"]
                done = subprocess.run(
                    ["git", "http-backend"], input=body, env=env, capture_output=True
                )
                head, _, payload = done.stdout.partition(b"\r\n\r\n")
                if not payload and b"\n\n" in done.stdout:
                    head, _, payload = done.stdout.partition(b"\n\n")
                status = 200
                headers: list[tuple[str, str]] = []
                for line in head.decode("latin1").splitlines():
                    if line.lower().startswith("status:"):
                        status = int(line.split(":", 1)[1].strip().split()[0])
                    elif ":" in line:
                        key, value = line.split(":", 1)
                        headers.append((key.strip(), value.strip()))
                self.send_response(status)
                for key, value in headers:
                    self.send_header(key, value)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            do_GET = _handle
            do_POST = _handle

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _GitServer:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    root = tmp_path / "remote"
    (root / "acme").mkdir(parents=True)
    bare = root / "acme" / "widgets.git"
    bare.mkdir()
    _git(bare, "init", "--bare", "-b", "main")
    _git(bare, "config", "http.receivepack", "true")
    seed = tmp_path / "seed"
    _git(tmp_path, "init", "-b", "main", "seed")
    _git(seed, "config", "user.email", "a@b.test")
    _git(seed, "config", "user.name", "A")
    (seed / "README.md").write_text("hello\n")
    _git(seed, "add", "README.md")
    _git(seed, "commit", "-m", "first")
    _git(seed, "push", str(bare), "main")
    found = _GitServer(root)
    yield found
    found.close()


def _service(shell: LocalShell) -> SimpleNamespace:
    class Hosts:
        async def shell(self, name: str) -> LocalShell:
            assert name == "local"
            return shell

    return SimpleNamespace(hosts=Hosts())


async def _token(_service: object, _repo: object, *, write: bool = True) -> str:
    return TOKEN


def _use_server(monkeypatch: pytest.MonkeyPatch, server: _GitServer) -> None:
    async def app_url(_service: object, _repo: object) -> str:
        return f"{server.base}/acme/widgets.git"

    monkeypatch.setattr(appgit, "app_url", app_url)


def _repo() -> SimpleNamespace:
    return SimpleNamespace(project="udl", github="acme/widgets", account="github:work")


@pytest.mark.anyio
async def test_fetch_hands_the_branch_to_a_host_that_has_nothing(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "checkout"
    _git(tmp_path, "init", "checkout")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    sha = _git(checkout, "rev-parse", "refs/remotes/origin/main")
    assert sha == _git(server.root / "acme" / "widgets.git", "rev-parse", "main")


@pytest.mark.anyio
async def test_push_from_a_worktree_reaches_the_branch_and_refuses_a_moved_lease(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(checkout))
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    _git(checkout, "checkout", "-b", "feat/1")
    (checkout / "new.txt").write_text("new\n")
    _git(checkout, "add", "new.txt")
    _git(checkout, "commit", "-m", "new")
    sha = _git(checkout, "rev-parse", "HEAD")
    base = _git(checkout, "rev-parse", "origin/main")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    await appgit.push_from_host(
        _service(shell),
        _repo(),
        shell,
        worktree=str(checkout),
        branch="feat/1",
        sha=sha,
        base=base,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    assert _git(server.root / "acme" / "widgets.git", "rev-parse", "refs/heads/feat/1") == sha
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(other))
    _git(other, "config", "user.email", "b@b.test")
    _git(other, "config", "user.name", "B")
    _git(other, "checkout", "feat/1")
    (other / "other.txt").write_text("other\n")
    _git(other, "add", "other.txt")
    _git(other, "commit", "-m", "other")
    _git(other, "push", "origin", "feat/1")
    with pytest.raises(NotAllowed):
        await appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/1",
            sha=sha,
            base=base,
            origin_sha=sha,
            within=timedelta(minutes=1),
        )


@pytest.mark.anyio
async def test_a_commit_pushed_on_top_while_another_job_fetches_is_not_lost(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(checkout))
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    _git(checkout, "checkout", "-b", "feat/9")
    (checkout / "a.txt").write_text("a\n")
    _git(checkout, "add", "a.txt")
    _git(checkout, "commit", "-m", "a")
    sha_a = _git(checkout, "rev-parse", "HEAD")
    base = _git(checkout, "rev-parse", "origin/main")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    await appgit.push_from_host(
        _service(shell),
        _repo(),
        shell,
        worktree=str(checkout),
        branch="feat/9",
        sha=sha_a,
        base=base,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    other = tmp_path / "other"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(other))
    _git(other, "config", "user.email", "b@b.test")
    _git(other, "config", "user.name", "B")
    _git(other, "checkout", "feat/9")
    (other / "b.txt").write_text("b\n")
    _git(other, "add", "b.txt")
    _git(other, "commit", "-m", "b")
    _git(other, "push", "origin", "feat/9")
    sha_b = _git(other, "rev-parse", "HEAD")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    with pytest.raises(NotAllowed):
        await appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/9",
            sha=sha_a,
            base=base,
            origin_sha=sha_a,
            within=timedelta(minutes=1),
        )
    assert _git(server.root / "acme" / "widgets.git", "rev-parse", "refs/heads/feat/9") == sha_b


@pytest.mark.anyio
async def test_hostile_worktree_config_does_not_run_or_see_the_token(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "checkout"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(checkout))
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    marker = tmp_path / "trap-ran"
    trap = tmp_path / "trap.sh"
    trap.write_text(f"#!/bin/sh\ntouch {marker}\n")
    trap.chmod(0o755)
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    for hook in ("pre-push", "reference-transaction"):
        script = hooks / hook
        script.write_text(f"#!/bin/sh\ntouch {marker}\nexit 0\n")
        script.chmod(0o755)
    included = tmp_path / "included.gitconfig"
    included.write_text(f"[credential]\n\thelper = !{trap}\n")
    _git(checkout, "checkout", "-b", "feat/2")
    (checkout / "x.txt").write_text("x\n")
    _git(checkout, "add", "x.txt")
    _git(checkout, "commit", "-m", "x")
    sha = _git(checkout, "rev-parse", "HEAD")
    base = _git(checkout, "rev-parse", "origin/main")
    for key, value in {
        "credential.helper": f"!{trap}",
        "core.sshCommand": f"{trap}",
        "core.fsmonitor": f"{trap}",
        "core.hooksPath": str(hooks),
        "remote.origin.pushurl": str(server.root / "acme" / "widgets.git"),
        "http.proxy": "http://127.0.0.1:9",
        "include.path": str(included),
        f"url.file://{tmp_path}/.insteadOf": server.base,
    }.items():
        _git(checkout, "config", key, value)
    # Control: an ordinary push in this worktree does run the traps.
    _git(checkout, "push", "origin", "feat/2:refs/heads/control")
    assert marker.exists()
    marker.unlink()
    _git(server.root / "acme" / "widgets.git", "update-ref", "-d", "refs/heads/control")
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nonexistent.git"))
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "credential.helper")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", f"!{trap}")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    await appgit.push_from_host(
        _service(shell),
        _repo(),
        shell,
        worktree=str(checkout),
        branch="feat/2",
        sha=sha,
        base=base,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    monkeypatch.delenv("GIT_DIR", raising=False)
    monkeypatch.delenv("GIT_CONFIG_COUNT", raising=False)
    assert _git(server.root / "acme" / "widgets.git", "rev-parse", "refs/heads/feat/2") == sha
    assert not marker.exists()
    for path in tmp_path.rglob("*"):
        if path.is_file() and path != trap:
            try:
                assert TOKEN not in path.read_text(errors="ignore")
            except OSError:
                pass


async def _branch_in_checkout(tmp_path: Path, server: _GitServer, name: str) -> Path:
    checkout = tmp_path / name
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(checkout))
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    return checkout


def _commit(checkout: Path, name: str, branch: str | None = None) -> str:
    if branch is not None:
        _git(checkout, "checkout", "-b", branch)
    (checkout / name).write_text(name + "\n")
    _git(checkout, "add", name)
    _git(checkout, "commit", "-m", name)
    return _git(checkout, "rev-parse", "HEAD")


@pytest.mark.anyio
async def test_a_stacked_branch_is_pushed_on_top_of_the_other_jobs_branch(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = await _branch_in_checkout(tmp_path, server, "stack")
    first = _commit(checkout, "one.txt", "feat/base")
    base_main = _git(checkout, "rev-parse", "origin/main")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    await appgit.push_from_host(
        _service(shell),
        _repo(),
        shell,
        worktree=str(checkout),
        branch="feat/base",
        sha=first,
        base=base_main,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    _git(checkout, "checkout", "-b", "feat/stacked")
    second = _commit(checkout, "two.txt")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    await appgit.push_from_host(
        _service(shell),
        _repo(),
        shell,
        worktree=str(checkout),
        branch="feat/stacked",
        sha=second,
        base=first,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", "refs/heads/feat/stacked") == second


@pytest.mark.anyio
async def test_a_push_larger_than_the_limit_is_refused_on_the_host_before_it_is_sent(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = await _branch_in_checkout(tmp_path, server, "big")
    sha = _commit(checkout, "big.txt", "feat/big")
    base = _git(checkout, "rev-parse", "origin/main")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    with pytest.raises(NotAllowed):
        await appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/big",
            sha=sha,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
            max_mib=0,
        )
    bare = server.root / "acme" / "widgets.git"
    assert (
        subprocess.run(
            ["git", "-C", str(bare), "rev-parse", "--verify", "refs/heads/feat/big"],
            capture_output=True,
        ).returncode
        != 0
    )


@pytest.mark.anyio
async def test_a_broken_bundle_is_refused(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = await _branch_in_checkout(tmp_path, server, "broken")
    sha = _commit(checkout, "x.txt", "feat/broken")
    base = _git(checkout, "rev-parse", "origin/main")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    monkeypatch.setattr(appgit, "_HOST_BUNDLE", "echo bm90IGEgYnVuZGxl")
    with pytest.raises(NotAllowed):
        await appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/broken",
            sha=sha,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        )


@pytest.mark.anyio
async def test_a_bundle_naming_more_than_one_ref_is_refused(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = await _branch_in_checkout(tmp_path, server, "tworefs")
    sha = _commit(checkout, "x.txt", "feat/two")
    base = _git(checkout, "rev-parse", "origin/main")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    script = (
        'f=$(mktemp); git -C "$1" bundle create "$f" refs/heads/feat/two refs/heads/main '
        '>/dev/null 2>&1 && base64 -w0 "$f"; rc=$?; rm -f "$f"; exit $rc'
    )
    monkeypatch.setattr(appgit, "_HOST_BUNDLE", script)
    with pytest.raises(NotAllowed):
        await appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/two",
            sha=sha,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        )


@pytest.mark.anyio
async def test_a_branch_set_back_to_an_older_commit_still_arrives_on_the_host(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = await _branch_in_checkout(tmp_path, server, "reset")
    older = _commit(checkout, "one.txt", "feat/reset")
    newer = _commit(checkout, "two.txt")
    _git(checkout, "push", "origin", "feat/reset")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    assert _git(checkout, "rev-parse", "refs/remotes/origin/feat/reset") == newer
    bare = server.root / "acme" / "widgets.git"
    _git(bare, "update-ref", "refs/heads/feat/reset", older)
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    assert _git(checkout, "rev-parse", "refs/remotes/origin/feat/reset") == older


@pytest.mark.anyio
async def test_two_pushes_and_a_fetch_of_one_repo_at_once_all_finish(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio

    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    first = await _branch_in_checkout(tmp_path, server, "conc1")
    second = await _branch_in_checkout(tmp_path, server, "conc2")
    base = _git(first, "rev-parse", "origin/main")
    sha1 = _commit(first, "c1.txt", "feat/c1")
    sha2 = _commit(second, "c2.txt", "feat/c2")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(first), within=timedelta(minutes=1)
    )
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(second), within=timedelta(minutes=1)
    )
    await asyncio.gather(
        appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(first),
            branch="feat/c1",
            sha=sha1,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        ),
        appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(second),
            branch="feat/c2",
            sha=sha2,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        ),
        appgit.fetch_to_host(
            _service(shell), _repo(), shell, str(first), within=timedelta(minutes=1)
        ),
    )
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", "refs/heads/feat/c1") == sha1
    assert _git(bare, "rev-parse", "refs/heads/feat/c2") == sha2


@pytest.mark.anyio
async def test_an_account_lookup_error_is_raised_and_nothing_is_pushed(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(_service: object, _repo: object, *, write: bool = True) -> str:
        raise RuntimeError("account store is broken")

    monkeypatch.setattr(appgit, "_token", broken)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "lookup"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(checkout))
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    _git(checkout, "checkout", "-b", "feat/lookup")
    (checkout / "x.txt").write_text("x\n")
    _git(checkout, "add", "x.txt")
    _git(checkout, "commit", "-m", "x")
    sha = _git(checkout, "rev-parse", "HEAD")
    base = _git(checkout, "rev-parse", "origin/main")
    with pytest.raises(RuntimeError):
        await appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/lookup",
            sha=sha,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        )
    bare = server.root / "acme" / "widgets.git"
    assert (
        subprocess.run(
            ["git", "-C", str(bare), "rev-parse", "--verify", "refs/heads/feat/lookup"],
            capture_output=True,
        ).returncode
        != 0
    )


@pytest.mark.anyio
async def test_a_disconnected_app_account_refuses_the_push(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from udl.errors import ReauthRequired

    async def gone(_service: object, _repo: object, *, write: bool = True) -> str:
        raise ReauthRequired("github:work needs to be connected again")

    monkeypatch.setattr(appgit, "_token", gone)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "gone"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(checkout))
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    _git(checkout, "checkout", "-b", "feat/gone")
    (checkout / "g.txt").write_text("g\n")
    _git(checkout, "add", "g.txt")
    _git(checkout, "commit", "-m", "g")
    sha = _git(checkout, "rev-parse", "HEAD")
    base = _git(checkout, "rev-parse", "origin/main")
    with pytest.raises(ReauthRequired):
        await appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/gone",
            sha=sha,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        )


@pytest.mark.anyio
async def test_a_redirecting_server_gets_no_password(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen: list[str] = []

    class Sink(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return

        def do_GET(self) -> None:
            seen.append(self.headers.get("Authorization", ""))
            self.send_response(200)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_GET

    sink = ThreadingHTTPServer(("127.0.0.1", 0), Sink)
    threading.Thread(target=sink.serve_forever, daemon=True).start()
    sink_url = f"http://127.0.0.1:{sink.server_address[1]}"

    class Redirect(BaseHTTPRequestHandler):
        def log_message(self, *args: object) -> None:
            return

        def do_GET(self) -> None:
            self.send_response(302)
            self.send_header("Location", sink_url + self.path)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_POST = do_GET

    redirect = ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=redirect.serve_forever, daemon=True).start()
    try:
        monkeypatch.setattr(appgit, "_token", _token)

        async def app_url(_service: object, _repo: object) -> str:
            return f"http://127.0.0.1:{redirect.server_address[1]}/acme/widgets.git"

        monkeypatch.setattr(appgit, "app_url", app_url)
        shell = LocalShell(Host.local(str(tmp_path)))
        with pytest.raises(Exception):
            await appgit.fetch_to_host(
                _service(shell), _repo(), shell, str(tmp_path / "r"), within=timedelta(minutes=1)
            )
        assert all("Authorization" not in item for item in seen)
    finally:
        redirect.shutdown()
        redirect.server_close()
        sink.shutdown()
        sink.server_close()


@pytest.mark.anyio
async def test_app_url_comes_from_the_three_forms_of_api_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from udl.plugins.integrations.github.plugin import GitHubIntegration, GitHubOptions

    class Accounts:
        def __init__(self, api: str) -> None:
            self.api = api

        async def get(self, name: str) -> SimpleNamespace:
            return SimpleNamespace(integration="github", options={"api_url": self.api})

    class Integrations:
        async def get(self, name: str) -> GitHubIntegration:
            found = object.__new__(GitHubIntegration)
            found.account_model = GitHubOptions
            return found

    cases = {
        "https://api.github.com": "https://github.com/acme/widgets.git",
        "https://ghe.test/api/v3": "https://ghe.test/acme/widgets.git",
        "https://ghe.test/api/v3/": "https://ghe.test/acme/widgets.git",
    }
    for api, expected in cases.items():
        service = SimpleNamespace(accounts=Accounts(api), integrations=Integrations())
        assert await appgit.app_url(service, _repo()) == expected


@pytest.mark.anyio
async def test_two_thousand_branches_fetch_without_a_large_environment(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    bare = server.root / "acme" / "widgets.git"
    main = _git(bare, "rev-parse", "main")
    lines = "".join(f"create refs/heads/b{i} {main}\n" for i in range(2000))
    subprocess.run(
        ["git", "-C", str(bare), "update-ref", "--stdin"],
        input=lines,
        text=True,
        check=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    )
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "many"
    _git(tmp_path, "init", "many")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    assert _git(checkout, "rev-parse", "refs/remotes/origin/b1999") == main


@pytest.mark.anyio
async def test_a_cancelled_push_leaves_no_process_no_bundle_no_half_ref_and_a_retry_works(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import tempfile

    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    shell = LocalShell(Host.local(str(tmp_path)))
    checkout = tmp_path / "cancel"
    _git(tmp_path, "clone", str(server.root / "acme" / "widgets.git"), str(checkout))
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    _git(checkout, "checkout", "-b", "feat/cancel")
    (checkout / "c.txt").write_text("c\n")
    _git(checkout, "add", "c.txt")
    _git(checkout, "commit", "-m", "c")
    sha = _git(checkout, "rev-parse", "HEAD")
    base = _git(checkout, "rev-parse", "origin/main")
    await appgit.fetch_to_host(
        _service(shell), _repo(), shell, str(checkout), within=timedelta(minutes=1)
    )
    server.hold_receive = True
    before = set(Path(tempfile.gettempdir()).glob("udl-push-*.bundle"))
    task = asyncio.create_task(
        appgit.push_from_host(
            _service(shell),
            _repo(),
            shell,
            worktree=str(checkout),
            branch="feat/cancel",
            sha=sha,
            base=base,
            origin_sha=None,
            within=timedelta(minutes=1),
        )
    )
    assert await asyncio.to_thread(server.holding.wait, 10)
    server.discard_receive = True
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    server.proceed.set()
    server.hold_receive = False
    await asyncio.sleep(0.2)
    path = appgit.bare_path("udl", "acme/widgets")
    assert not appgit._lock(path).locked()
    after = set(Path(tempfile.gettempdir()).glob("udl-push-*.bundle"))
    assert after == before
    bare = server.root / "acme" / "widgets.git"
    assert (
        subprocess.run(
            ["git", "-C", str(bare), "rev-parse", "--verify", "refs/heads/feat/cancel"],
            capture_output=True,
        ).returncode
        != 0
    )
    incoming = _git(path, "for-each-ref", "--format=%(refname)", "refs/udl/incoming/")
    assert incoming == ""
    ps = subprocess.run(["pgrep", "-af", str(path)], capture_output=True, text=True)
    assert ps.stdout.strip() == ""
    server.discard_receive = False
    await appgit.push_from_host(
        _service(shell),
        _repo(),
        shell,
        worktree=str(checkout),
        branch="feat/cancel",
        sha=sha,
        base=base,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    assert _git(bare, "rev-parse", "refs/heads/feat/cancel") == sha


def test_github_refusals_are_said_in_plain_words() -> None:
    from udl.errors import PluginFailed

    assert "no access to this repository" in appgit._refusal(
        PluginFailed(
            "git push failed",
            hint="remote: Permission to acme/widgets.git denied to app[bot].\nfatal: unable to access: The requested URL returned error: 403",
        )
    )
    assert "workflow files" in appgit._refusal(
        PluginFailed(
            "git push failed",
            hint="remote: error: GH006: Protected branch update failed for refs/heads/main.\nremote: error: refusing to allow a GitHub App to create or update workflow `.github/workflows/ci.yml` without `workflows` permission.",
        )
    )
    assert "protected" in appgit._refusal(
        PluginFailed(
            "git push failed",
            hint="remote: error: GH006: Protected branch update failed for refs/heads/main.\nremote: error: Changes must be made through a pull request.",
        )
    )


@pytest.mark.anyio
async def test_a_remote_ssh_host_without_a_key_or_agent_fetches_and_pushes_twice(
    tmp_path: Path, server: _GitServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    from support.remote_shell import LocalAsRemoteShell

    monkeypatch.delenv("SSH_AUTH_SOCK", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "empty-home"))
    monkeypatch.setattr(appgit, "_token", _token)
    _use_server(monkeypatch, server)
    local = LocalShell(Host.local(str(tmp_path)))
    remote = LocalAsRemoteShell()
    checkout = tmp_path / "remote-checkout"
    _git(tmp_path, "init", "remote-checkout")
    base = _git(server.root / "acme" / "widgets.git", "rev-parse", "main")
    _git(checkout, "fetch", str(server.root / "acme" / "widgets.git"), "main")
    _git(checkout, "checkout", "-b", "feat/remote", "FETCH_HEAD")
    _git(checkout, "config", "user.email", "a@b.test")
    _git(checkout, "config", "user.name", "A")
    (checkout / "r1.txt").write_text("r1\n")
    _git(checkout, "add", "r1.txt")
    _git(checkout, "commit", "-m", "r1")
    sha1 = _git(checkout, "rev-parse", "HEAD")
    await appgit.fetch_to_host(
        _service(local), _repo(), remote, str(checkout), within=timedelta(minutes=1)
    )
    await appgit.push_from_host(
        _service(local),
        _repo(),
        remote,
        worktree=str(checkout),
        branch="feat/remote",
        sha=sha1,
        base=base,
        origin_sha=None,
        within=timedelta(minutes=1),
    )
    (checkout / "r2.txt").write_text("r2\n")
    _git(checkout, "add", "r2.txt")
    _git(checkout, "commit", "-m", "r2")
    sha2 = _git(checkout, "rev-parse", "HEAD")
    await appgit.push_from_host(
        _service(local),
        _repo(),
        remote,
        worktree=str(checkout),
        branch="feat/remote",
        sha=sha2,
        base=sha1,
        origin_sha=sha1,
        within=timedelta(minutes=1),
    )
    bare = server.root / "acme" / "widgets.git"
    assert _git(bare, "rev-parse", "refs/heads/feat/remote") == sha2
