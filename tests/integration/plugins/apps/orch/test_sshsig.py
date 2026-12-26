"""62.3: sshsig signs commit bytes and git verify-commit accepts it (and refuses a changed byte)."""

from __future__ import annotations

import subprocess
from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import timedelta
from pathlib import Path

import pytest

from udl.errors import PluginFailed
from udl.hosts.shell import Host, LocalShell, ResourceLimits
from udl.plugins.apps.orch import sshsig
from udl.plugins.integrations.github import signing


def _git(cwd: Path, *args: str, stdin: bytes | None = None) -> bytes:
    done = subprocess.run(  # noqa: S603
        ["git", *args],  # noqa: S607
        cwd=cwd,
        input=stdin,
        capture_output=True,
        check=True,
    )
    return done.stdout


def test_git_verify_commit_accepts_the_signature_and_refuses_one_changed_byte(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.name", "A")
    _git(repo, "config", "user.email", "a@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "file.txt").write_text("one\n")
    _git(repo, "add", "file.txt")
    _git(repo, "commit", "-m", "one")
    raw = _git(repo, "cat-file", "commit", "HEAD")
    private, public = signing.generate_key()
    signed = sshsig.sign_commit(raw, private)
    assert signed != raw
    sha = _git(repo, "hash-object", "-t", "commit", "-w", "--stdin", stdin=signed).decode().strip()
    _git(repo, "update-ref", "refs/heads/main", sha)
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f"a@example.com {public}\n")
    _git(repo, "config", "gpg.format", "ssh")
    _git(repo, "config", "gpg.ssh.allowedSignersFile", str(allowed))
    _git(repo, "verify-commit", sha)
    changed = signed.replace(b"one\n", b"two\n", 1)
    changed_sha = (
        _git(repo, "hash-object", "-t", "commit", "-w", "--stdin", stdin=changed).decode().strip()
    )
    with pytest.raises(subprocess.CalledProcessError):
        _git(repo, "verify-commit", changed_sha)
    # Signing twice changes nothing.
    assert sshsig.sign_commit(raw, private) == signed


async def test_sign_range_signs_commits_oldest_first_keeps_merges_and_trees(
    tmp_path: Path,
) -> None:
    from udl.hosts.shell import Host, LocalShell

    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    for key, value in (
        ("user.name", "A"),
        ("user.email", "a@example.com"),
        ("commit.gpgsign", "false"),
    ):
        _git(repo, "config", key, value)
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "feat")
    (repo / "one.txt").write_text("one\n")
    _git(repo, "add", "one.txt")
    _git(repo, "commit", "-m", "one")
    (repo / "umlaut.txt").write_text("ümlaut\n")
    _git(repo, "add", "umlaut.txt")
    _git(repo, "commit", "--allow-empty-message", "-m", "")
    _git(repo, "switch", "-c", "other", base)
    (repo / "side.txt").write_text("side\n")
    _git(repo, "add", "side.txt")
    _git(repo, "commit", "-m", "side")
    _git(repo, "switch", "feat")
    _git(repo, "merge", "--no-ff", "other", "-m", "merge")
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    other_before = _git(repo, "rev-parse", "refs/heads/other").decode().strip()
    tree_before = _git(repo, "rev-parse", "HEAD^{tree}").decode().strip()
    files_before = {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()}
    private, public = signing.generate_key()
    shell = LocalShell(Host.local(str(tmp_path)))
    new_head = await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    assert new_head != head
    assert _git(repo, "rev-parse", "refs/heads/feat").decode().strip() == new_head
    assert _git(repo, "rev-parse", "refs/heads/other").decode().strip() == other_before
    assert _git(repo, "rev-parse", "refs/heads/main").decode().strip() == base
    assert _git(repo, "rev-parse", "HEAD^{tree}").decode().strip() == tree_before
    files_after = {p.name: p.read_bytes() for p in repo.iterdir() if p.is_file()}
    assert files_after == files_before
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f"a@example.com {public}\n")
    _git(repo, "config", "gpg.format", "ssh")
    _git(repo, "config", "gpg.ssh.allowedSignersFile", str(allowed))
    commits = _git(repo, "rev-list", "--reverse", f"{base}..{new_head}").decode().split()
    assert len(commits) == 4
    for sha in commits:
        _git(repo, "verify-commit", sha)
    merges = _git(repo, "rev-list", "--merges", f"{base}..{new_head}").decode().split()
    assert len(merges) == 1
    assert len(_git(repo, "rev-list", "--parents", "-n", "1", merges[0]).decode().split()) == 3
    # signing again changes nothing
    again = await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, new_head, private)
    assert again == new_head


def _init_repo(path: Path) -> Path:
    path.mkdir()
    _git(path, "init", "-b", "main")
    for key, value in (
        ("user.name", "A"),
        ("user.email", "a@example.com"),
        ("commit.gpgsign", "false"),
    ):
        _git(path, "config", key, value)
    return path


async def test_sign_range_handles_three_hundred_commits(tmp_path: Path) -> None:
    from udl.hosts.shell import Host, LocalShell

    repo = _init_repo(tmp_path / "repo")
    (repo / "f").write_text("0\n")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "feat")
    for number in range(1, 301):
        (repo / "f").write_text(f"{number}\n")
        _git(repo, "commit", "-am", f"c{number}")
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    private, _public = signing.generate_key()
    shell = LocalShell(Host.local(str(tmp_path)))
    new_head = await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    assert new_head != head
    assert len(_git(repo, "rev-list", f"{base}..{new_head}").decode().split()) == 300
    assert sshsig.verify_commit(_git(repo, "cat-file", "commit", new_head), private)


async def test_sign_range_reads_a_latin1_commit(tmp_path: Path) -> None:
    from udl.hosts.shell import Host, LocalShell

    repo = _init_repo(tmp_path / "repo")
    (repo / "f").write_text("0\n")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "feat")
    _git(
        repo,
        "-c",
        "i18n.commitEncoding=ISO-8859-1",
        "commit",
        "--allow-empty",
        "-F",
        "-",
        stdin="grüße\n".encode("latin-1"),
    )
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    private, _public = signing.generate_key()
    shell = LocalShell(Host.local(str(tmp_path)))
    new_head = await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    raw = _git(repo, "cat-file", "commit", new_head)
    assert b"gr\xfc\xdfe" in raw
    assert sshsig.verify_commit(raw, private)


async def test_sign_range_does_not_follow_a_replaced_commit(tmp_path: Path) -> None:
    from udl.hosts.shell import Host, LocalShell

    repo = _init_repo(tmp_path / "repo")
    (repo / "f").write_text("0\n")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "feat")
    (repo / "f").write_text("1\n")
    _git(repo, "commit", "-am", "real")
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    (repo / "g").write_text("fake\n")
    _git(repo, "add", "g")
    fake_tree = _git(repo, "write-tree").decode().strip()
    fake = _git(repo, "commit-tree", fake_tree, "-p", base, "-m", "fake").decode().strip()
    real_tree = _git(repo, "rev-parse", f"{head}^{{tree}}").decode().strip()
    _git(repo, "replace", head, fake)
    private, _public = signing.generate_key()
    shell = LocalShell(Host.local(str(tmp_path)))
    new_head = await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    assert _git(repo, "rev-parse", f"{new_head}^{{tree}}").decode().strip() == real_tree


async def test_sign_range_keeps_origin_commits_merged_in(tmp_path: Path) -> None:
    from udl.hosts.shell import Host, LocalShell

    repo = _init_repo(tmp_path / "repo")
    (repo / "f").write_text("0\n")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "other", base)
    (repo / "o").write_text("o\n")
    _git(repo, "add", "o")
    _git(repo, "commit", "-m", "other")
    other = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "update-ref", "refs/remotes/origin/other", other)
    _git(repo, "switch", "-c", "feat", base)
    (repo / "f").write_text("1\n")
    _git(repo, "commit", "-am", "feat")
    _git(repo, "merge", "--no-ff", "other", "-m", "merge")
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    private, _public = signing.generate_key()
    shell = LocalShell(Host.local(str(tmp_path)))
    new_head = await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    assert _git(repo, "cat-file", "-t", other) == b"commit\n"
    assert _git(repo, "merge-base", "--is-ancestor", other, new_head) == b""


def test_a_signature_with_version_two_is_not_valid() -> None:
    import base64

    private, _public = signing.generate_key()
    raw = b"tree " + b"0" * 40 + b"\nauthor A <a@e> 1 +0000\ncommitter A <a@e> 1 +0000\n\nmsg\n"
    armor = sshsig.sign_bytes(raw, private).encode()
    lines = armor.splitlines()
    blob = bytearray(base64.b64decode(b"".join(lines[1:-1])))
    assert blob[6:10] == b"\x00\x00\x00\x01"
    blob[6:10] = b"\x00\x00\x00\x02"
    changed = b"\n".join([lines[0], base64.b64encode(bytes(blob)), lines[-1]])

    def as_commit(signature: bytes) -> bytes:
        header = b"\n ".join(signature.splitlines())
        return raw.replace(b"\n\n", b"\ngpgsig " + header + b"\n\n", 1)

    assert sshsig.verify_commit(as_commit(armor), private)
    assert not sshsig.verify_commit(as_commit(changed), private)


async def test_a_shell_that_sends_other_bytes_than_the_sha_says_is_refused(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "f").write_text("0\n")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "feat")
    (repo / "f").write_text("1\n")
    _git(repo, "commit", "-am", "one")
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    private, _public = signing.generate_key()
    shell = LocalShell(Host.local(str(tmp_path)))
    original = shell.stream

    async def tampered(
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> AsyncIterator[bytes]:
        if "cat-file" in argv:
            pieces = [
                piece
                async for piece in original(
                    argv,
                    cwd=cwd,
                    env=env,
                    secret_env=secret_env,
                    stdin=stdin,
                    within=within,
                    limits=limits,
                    unit=unit,
                )
            ]
            yield b"".join(pieces).replace(b"one", b"two", 1)
        else:
            async for piece in original(
                argv,
                cwd=cwd,
                env=env,
                secret_env=secret_env,
                stdin=stdin,
                within=within,
                limits=limits,
                unit=unit,
            ):
                yield piece

    object.__setattr__(shell, "stream", tampered)
    with pytest.raises(PluginFailed):
        await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    assert _git(repo, "rev-parse", "refs/heads/feat").decode().strip() == head


@pytest.mark.parametrize(
    "bad",
    ["truncated", "size", "ascii"],
)
async def test_a_malformed_host_reply_is_a_plugin_failure(tmp_path: Path, bad: str) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "f").write_text("0\n")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "feat")
    (repo / "f").write_text("1\n")
    _git(repo, "commit", "-am", "one")
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    private, _public = signing.generate_key()
    shell = LocalShell(Host.local(str(tmp_path)))
    original = shell.stream

    async def malformed(
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        secret_env: Mapping[str, str] | None = None,
        stdin: bytes | None = None,
        within: timedelta | None = None,
        limits: ResourceLimits | None = None,
        unit: str | None = None,
    ) -> AsyncIterator[bytes]:
        if "cat-file" in argv and bad == "truncated":
            yield f"{head} commit 99\nshort".encode()
        elif "cat-file" in argv and bad == "size":
            yield f"{head} commit nope\n".encode()
        elif "rev-list" in argv and bad == "ascii":
            yield b"\xff\n"
        else:
            async for piece in original(
                argv,
                cwd=cwd,
                env=env,
                secret_env=secret_env,
                stdin=stdin,
                within=within,
                limits=limits,
                unit=unit,
            ):
                yield piece

    object.__setattr__(shell, "stream", malformed)
    with pytest.raises(PluginFailed) as caught:
        await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    assert caught.value.message == "The host sent an answer udl could not read"


async def test_update_ref_failing_for_another_reason_shows_gits_own_words(
    tmp_path: Path,
) -> None:
    repo = _init_repo(tmp_path / "repo")
    (repo / "f").write_text("0\n")
    _git(repo, "add", "f")
    _git(repo, "commit", "-m", "base")
    base = _git(repo, "rev-parse", "HEAD").decode().strip()
    _git(repo, "switch", "-c", "feat")
    (repo / "f").write_text("1\n")
    _git(repo, "commit", "-am", "one")
    head = _git(repo, "rev-parse", "HEAD").decode().strip()
    private, _public = signing.generate_key()
    lock = repo / ".git" / "refs" / "heads" / "feat.lock"
    lock.write_text("locked\n")
    shell = LocalShell(Host.local(str(tmp_path)))
    with pytest.raises(PluginFailed) as caught:
        await sshsig.sign_range(shell, str(repo), "refs/heads/feat", base, head, private)
    text = f"{caught.value.message}\n{caught.value.hint or ''}".lower()
    assert "lock" in text or "unable" in text or "another git process" in text
    assert "moved" not in text
    assert _git(repo, "rev-parse", "refs/heads/feat").decode().strip() == head
