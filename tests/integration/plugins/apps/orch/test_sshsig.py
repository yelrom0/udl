"""62.3: sshsig signs commit bytes and git verify-commit accepts it (and refuses a changed byte)."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from udl.plugins.apps.orch import sshsig


def _git(cwd: Path, *args: str, input: bytes | None = None) -> bytes:
    done = subprocess.run(["git", *args], cwd=cwd, input=input, capture_output=True, check=True)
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
    private, public = sshsig.generate_key()
    signed = sshsig.sign_commit(raw, private)
    assert signed != raw
    sha = _git(repo, "hash-object", "-t", "commit", "-w", "--stdin", input=signed).decode().strip()
    _git(repo, "update-ref", "refs/heads/main", sha)
    allowed = tmp_path / "allowed_signers"
    allowed.write_text(f"a@example.com {public}\n")
    _git(repo, "config", "gpg.format", "ssh")
    _git(repo, "config", "gpg.ssh.allowedSignersFile", str(allowed))
    _git(repo, "verify-commit", sha)
    changed = signed.replace(b"one\n", b"two\n", 1)
    changed_sha = (
        _git(repo, "hash-object", "-t", "commit", "-w", "--stdin", input=changed).decode().strip()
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
    private, public = sshsig.generate_key()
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
