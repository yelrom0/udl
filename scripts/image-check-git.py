"""The image's git check: git works as udl's user under a read-only root, and appgit pushes
over HTTPS to a local server. Run inside the built image by scripts/image-check.sh."""

import asyncio
import base64
import ipaddress
import os
import ssl
import subprocess
import sys
import threading
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

TOKEN = "image-check-token"  # noqa: S105


def make_certificate(cert: Path, key: Path) -> None:
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.now(UTC)
    built = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(private.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now)
        .not_valid_after(now + timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.IPv4Address("127.0.0.1")), x509.DNSName("localhost")]
            ),
            critical=False,
        )
        .sign(private, hashes.SHA256())
    )
    cert.write_bytes(built.public_bytes(serialization.Encoding.PEM))
    key.write_bytes(
        private.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    key.chmod(0o600)


def run(*args: str, cwd: Path | None = None) -> str:
    done = subprocess.run(  # noqa: S603
        args,
        cwd=cwd,
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1"},
    )
    return done.stdout.strip()


def check_git() -> None:
    version = run("git", "--version")
    if not version.startswith("git version 2.47.3"):
        raise RuntimeError(version)
    exec_path = Path(run("git", "--exec-path"))
    if not (exec_path / "git-remote-https").exists():
        raise RuntimeError(f"git-remote-https is missing from {exec_path}")
    if not Path("/etc/ssl/certs/ca-certificates.crt").is_file():
        raise RuntimeError("CA certificates are missing")
    for folder in (Path("/data"), Path("/tmp")):  # noqa: S108
        probe = folder / "git-check-write"
        probe.write_text("ok")
        probe.unlink()
    try:
        Path("/app/git-check-write").write_text("no")
    except OSError:
        pass
    else:
        raise RuntimeError("/app is writable under --read-only")
    run("git", "init", "--bare", "/data/git-check.git")
    if not Path("/data/git-check.git/HEAD").is_file():
        raise RuntimeError("git init --bare made no repository")


def make_remote() -> tuple[Path, str, Path, str]:
    remote = Path("/data/git-remote/acme/widgets.git")
    remote.parent.mkdir(parents=True)
    run("git", "init", "--bare", "-b", "main", str(remote))
    run("git", "--git-dir", str(remote), "config", "http.receivepack", "true")
    seed = Path("/data/seed")
    seed.mkdir()
    run("git", "init", "-b", "main", cwd=seed)
    run("git", "-C", str(seed), "config", "user.email", "image-check@example.invalid")
    run("git", "-C", str(seed), "config", "user.name", "image-check")
    (seed / "README.md").write_text("seed\n")
    run("git", "-C", str(seed), "add", "README.md")
    run("git", "-C", str(seed), "commit", "-m", "seed")
    run("git", "-C", str(seed), "push", str(remote), "main")
    main_sha = run("git", "-C", str(seed), "rev-parse", "HEAD")
    work = Path("/data/work")
    run("git", "clone", str(remote), str(work))
    run("git", "-C", str(work), "config", "user.email", "image-check@example.invalid")
    run("git", "-C", str(work), "config", "user.name", "image-check")
    run("git", "-C", str(work), "checkout", "-b", "feat/1")
    (work / "work.txt").write_text("work\n")
    run("git", "-C", str(work), "add", "work.txt")
    run("git", "-C", str(work), "commit", "-m", "feat: work")
    sha = run("git", "-C", str(work), "rev-parse", "HEAD")
    return remote, main_sha, work, sha


def start_server(cert: Path, key: Path) -> ThreadingHTTPServer:
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return

        def _handle(self) -> None:
            auth = self.headers.get("Authorization", "")
            given = ""
            if auth.startswith("Basic "):
                given = base64.b64decode(auth[6:]).decode().partition(":")[2]
            if given != TOKEN:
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
            env = {
                **os.environ,
                "GIT_PROJECT_ROOT": "/data/git-remote",
                "GIT_HTTP_EXPORT_ALL": "1",
                "PATH_INFO": self.path.split("?", 1)[0],
                "QUERY_STRING": self.path.split("?", 1)[1] if "?" in self.path else "",
                "REQUEST_METHOD": self.command,
                "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                "CONTENT_LENGTH": str(len(body)),
                "REMOTE_USER": "x-access-token",
            }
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
                    name, value = line.split(":", 1)
                    headers.append((name.strip(), value.strip()))
            self.send_response(status)
            for name, value in headers:
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = _handle  # noqa: N815
        do_POST = _handle  # noqa: N815

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(cert), str(key))
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


@dataclass
class Repo:
    project: str
    github: str
    account: str


async def push_through_appgit(port: int, work: Path, main_sha: str, sha: str) -> None:
    from udl.config import DBConnectionConfig, DBSettings, SecretsSettings, Settings
    from udl.core.service import UDLService
    from udl.hosts import Host
    from udl.plugins.apps.orch import appgit
    from udl.plugins.databases.memory import MemoryDatabase
    from udl.plugins.registry import DATABASES, SECRETS, PluginRegistry
    from udl.plugins.secrets.memory import MemorySecretStore

    settings = Settings(
        download_dir=Path("/data/git-check-downloads"),
        db=DBSettings(
            connections=[
                DBConnectionConfig(name="local", plugin="memory", url="memory://", primary=True)
            ]
        ),
        secrets=SecretsSettings(store="memory"),
    )
    plugins = PluginRegistry()
    plugins.register(DATABASES, MemoryDatabase)
    plugins.register(SECRETS, MemorySecretStore)
    cert = "/data/git-check.crt"
    os.environ["GIT_SSL_CAINFO"] = cert
    host = Host.local("/data/git-check-work").model_copy(update={"env": {"GIT_SSL_CAINFO": cert}})

    async def token(_service: object, _repo: object, *, write: bool = True) -> str:
        return TOKEN

    async def url(_service: object, _repo: object) -> str:
        return f"https://127.0.0.1:{port}/acme/widgets.git"

    async with UDLService(settings, registry=plugins) as service:
        await service.db.upsert_record(host)
        shell = await service.hosts.shell("local")
        repo = Repo(project="check", github="acme/widgets", account="github:work")
        original_token = appgit.__dict__["_token"]
        original_url = appgit.app_url
        appgit.__dict__["_token"] = token
        appgit.app_url = url
        try:
            await appgit.fetch_to_host(
                service, repo, shell, str(work), within=timedelta(seconds=60)
            )
            await appgit.push_from_host(
                service,
                repo,
                shell,
                worktree=str(work),
                branch="feat/1",
                sha=sha,
                base=main_sha,
                origin_sha="",
                within=timedelta(seconds=60),
            )
        finally:
            appgit.__dict__["_token"] = original_token
            appgit.app_url = original_url


def main() -> None:
    check_git()
    remote, main_sha, work, sha = make_remote()
    cert = Path("/data/git-check.crt")
    key = Path("/data/git-check.key")
    make_certificate(cert, key)
    server = start_server(cert, key)
    port = server.server_address[1]
    try:
        asyncio.run(push_through_appgit(port, work, main_sha, sha))
    finally:
        server.shutdown()
        server.server_close()
    pushed = run("git", "--git-dir", str(remote), "rev-parse", "refs/heads/feat/1")
    if pushed != sha:
        raise RuntimeError(f"the remote has {pushed}, not {sha}")
    sys.stdout.write("git push ok\n")


if __name__ == "__main__":
    main()
