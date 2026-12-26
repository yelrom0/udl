"""A real smart-HTTP git server for tests, in front of `git http-backend`, with Basic auth."""

from __future__ import annotations

import base64
import os
import subprocess
import threading
from collections.abc import Callable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


class GitServer:
    """A real smart-HTTP git server in front of `git http-backend`, with Basic auth."""

    def __init__(
        self,
        root: Path,
        token: str | Callable[[], str] = "ghs_secret_app_token",  # noqa: S107
        accepts: Callable[[str], bool] | None = None,
    ) -> None:
        self.root = root
        self._token = token
        self.accepts = accepts
        self.seen_auth: list[str] = []
        self.hold_receive = False
        self.discard_receive = False
        self.holding = threading.Event()
        self.proceed = threading.Event()
        server = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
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
                given = ""
                if auth.startswith("Basic "):
                    given = base64.b64decode(auth[6:]).decode().partition(":")[2]
                ok = server.accepts(given) if server.accepts is not None else given == server.token
                if not ok:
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
                    ["git", "http-backend"],  # noqa: S607
                    input=body,
                    env=env,
                    capture_output=True,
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

            do_GET = _handle  # noqa: N815
            do_POST = _handle  # noqa: N815

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    @property
    def token(self) -> str:
        return self._token() if callable(self._token) else self._token

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def close(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def make_git_server(
    root: Path,
    token: str | Callable[[], str] = "ghs_secret_app_token",  # noqa: S107
) -> GitServer:
    """A `GitServer` over `root`, which must hold `<owner>/<repo>.git` bare repositories."""
    return GitServer(root, token)


def git(cwd: Path, *args: str) -> str:
    """Run git in `cwd` with the user's global and system config off, and return its stdout."""
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    )
    return done.stdout.strip()
