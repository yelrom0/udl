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
