"""OpenSSH sshsig signatures for git commits (PROTOCOL.sshsig, namespace `git`, sha512)."""

from __future__ import annotations

import base64
import hashlib
import struct
from typing import TYPE_CHECKING, Final

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

if TYPE_CHECKING:
    from udl.hosts.shell import HostShell

MAGIC: Final = b"SSHSIG"
NAMESPACE: Final = b"git"
HASH_ALGORITHM: Final = b"sha512"
UNREADABLE: Final = "The host sent an answer udl could not read"


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def _public_blob(public: bytes) -> bytes:
    return _string(b"ssh-ed25519") + _string(public)


def sign_bytes(data: bytes, private_key: bytes) -> str:
    """An armored sshsig signature over `data` (namespace `git`, sha512)."""
    key = serialization.load_ssh_private_key(private_key, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("only Ed25519 keys are supported")
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw
    )
    prefix = (
        MAGIC
        + struct.pack(">I", 1)
        + _string(_public_blob(public))
        + _string(NAMESPACE)
        + _string(b"")
        + _string(HASH_ALGORITHM)
    )
    signed = (
        MAGIC
        + _string(NAMESPACE)
        + _string(b"")
        + _string(HASH_ALGORITHM)
        + _string(hashlib.sha512(data).digest())
    )
    signature = key.sign(signed)
    blob = prefix + _string(_string(b"ssh-ed25519") + _string(signature))
    encoded = base64.b64encode(blob).decode("ascii")
    lines = [encoded[i : i + 70] for i in range(0, len(encoded), 70)]
    return "\n".join(["-----BEGIN SSH SIGNATURE-----", *lines, "-----END SSH SIGNATURE-----"])


def sign_commit(raw: bytes, private_key: bytes) -> bytes:
    """`raw` commit bytes with an sshsig `gpgsig` header (any old one is replaced)."""
    head, sep, message = raw.partition(b"\n\n")
    if not sep:
        raise ValueError("not a commit: no header separator")
    headers: list[bytes] = []
    skip = False
    for line in head.split(b"\n"):
        if skip and line.startswith(b" "):
            continue
        skip = False
        if line.startswith((b"gpgsig ", b"gpgsig-sha256 ")):
            skip = True
            continue
        headers.append(line)
    # The signature is over the commit without its gpgsig header.
    unsigned = b"\n".join(headers) + b"\n\n" + message
    signature = sign_bytes(unsigned, private_key).encode("ascii")
    sig_lines = signature.split(b"\n")
    gpgsig = b"\n".join([b"gpgsig " + sig_lines[0], *(b" " + one for one in sig_lines[1:])])
    return b"\n".join([*headers, gpgsig]) + b"\n\n" + message


def _unsigned_and_sig(raw: bytes) -> tuple[bytes, str] | None:
    """The commit without its gpgsig header, and the armored signature if it has one."""
    head, sep, message = raw.partition(b"\n\n")
    if not sep:
        return None
    headers: list[bytes] = []
    sig_lines: list[bytes] = []
    in_sig = False
    for line in head.split(b"\n"):
        if in_sig and line.startswith(b" "):
            sig_lines.append(line[1:])
            continue
        in_sig = False
        if line.startswith(b"gpgsig "):
            in_sig = True
            sig_lines.append(line[len(b"gpgsig ") :])
            continue
        if line.startswith(b"gpgsig-sha256 "):
            in_sig = True
            continue
        headers.append(line)
    if not sig_lines:
        return None
    return b"\n".join(headers) + b"\n\n" + message, b"\n".join(sig_lines).decode("ascii")


def verify_commit(raw: bytes, private_key: bytes) -> bool:
    """Whether `raw` carries a valid sshsig made by `private_key`."""
    found = _unsigned_and_sig(raw)
    if found is None:
        return False
    unsigned, armored = found
    lines = armored.splitlines()
    if len(lines) < 3 or not lines[0].startswith("-----BEGIN SSH SIGNATURE"):
        return False
    try:
        blob = base64.b64decode("".join(lines[1:-1]))
    except ValueError:
        return False
    if blob[:6] != MAGIC or len(blob) < 10:
        return False
    if struct.unpack(">I", blob[6:10])[0] != 1:
        return False
    pos = 10

    def take() -> bytes:
        nonlocal pos
        size = struct.unpack(">I", blob[pos : pos + 4])[0]
        pos += 4
        value = blob[pos : pos + size]
        pos += size
        return value

    try:
        _pub = take()
        namespace = take()
        _reserved = take()
        hash_alg = take()
        sig_blob = take()
    except struct.error:
        return False
    if namespace != NAMESPACE or hash_alg != HASH_ALGORITHM or pos != len(blob):
        return False
    spos = 0
    try:
        n = struct.unpack(">I", sig_blob[spos : spos + 4])[0]
        spos += 4
        alg = sig_blob[spos : spos + n]
        spos += n
        n = struct.unpack(">I", sig_blob[spos : spos + 4])[0]
        spos += 4
        signature = sig_blob[spos : spos + n]
    except struct.error:
        return False
    if alg != b"ssh-ed25519":
        return False
    key = serialization.load_ssh_private_key(private_key, password=None)
    if not isinstance(key, Ed25519PrivateKey):
        return False
    signed = (
        MAGIC
        + _string(NAMESPACE)
        + _string(b"")
        + _string(HASH_ALGORITHM)
        + _string(hashlib.sha512(unsigned).digest())
    )
    try:
        key.public_key().verify(signature, signed)
    except InvalidSignature:
        return False
    return True


def _split_commit(raw: bytes) -> tuple[bytes, list[bytes], list[bytes], bytes]:
    """A commit's tree, parents, other headers and message."""
    head, sep, message = raw.partition(b"\n\n")
    if not sep:
        raise ValueError("not a commit: no header separator")
    tree = b""
    parents: list[bytes] = []
    other: list[bytes] = []
    skip = False
    for line in head.split(b"\n"):
        if skip and line.startswith(b" "):
            continue
        skip = False
        if line.startswith((b"gpgsig ", b"gpgsig-sha256 ")):
            skip = True
            continue
        if line.startswith(b"tree "):
            tree = line
        elif line.startswith(b"parent "):
            parents.append(line[len(b"parent ") :])
        else:
            other.append(line)
    return tree, parents, other, message


async def sign_range(
    shell: HostShell, worktree: str, branch: str, base: str, head: str, private_key: bytes
) -> str:
    """Sign `base..head` oldest first, rewrite the branch with `update-ref`, and return its new
    head. `branch` is a full ref (`refs/heads/<name>`). The key stays here: the host only reads
    commits and writes finished objects."""
    from udl.errors import PluginFailed

    clean = [
        "env",
        "-u",
        "GIT_DIR",
        "-u",
        "GIT_WORK_TREE",
        "-u",
        "GIT_INDEX_FILE",
        "-u",
        "GIT_OBJECT_DIRECTORY",
        "-u",
        "GIT_ALTERNATE_OBJECT_DIRECTORIES",
        "-u",
        "GIT_CONFIG",
        "-u",
        "GIT_CONFIG_COUNT",
        "-u",
        "GIT_CONFIG_PARAMETERS",
        "GIT_NO_REPLACE_OBJECTS=1",
        "git",
        "-C",
        worktree,
    ]

    async def ask(argv: list[str], stdin: bytes | None = None) -> str:
        done = await shell.run([*clean, *argv], stdin=stdin, check=True)
        return done.stdout

    async def ask_bytes(argv: list[str], stdin: bytes | None = None) -> bytes:
        pieces = [piece async for piece in shell.stream([*clean, *argv], stdin=stdin)]
        return b"".join(pieces)

    for _attempt in range(5):
        try:
            listing = (
                await ask_bytes(
                    [
                        "rev-list",
                        "--reverse",
                        "--topo-order",
                        "--parents",
                        head,
                        "--not",
                        base,
                        "--remotes=origin",
                    ]
                )
            ).decode("ascii")
        except UnicodeDecodeError as error:
            raise PluginFailed(UNREADABLE) from error
        rows = [line.split() for line in listing.splitlines() if line.strip()]
        if not rows:
            return head
        order = [row[0] for row in rows]
        parents_by = {row[0]: row[1:] for row in rows}
        data = await ask_bytes(["cat-file", "--batch"], ("\n".join(order) + "\n").encode())
        raw_by: dict[str, bytes] = {}
        pos = 0
        for sha in order:
            try:
                end = data.index(b"\n", pos)
                header = data[pos:end].split()
                if len(header) < 3 or header[1] != b"commit":
                    raise ValueError
                size = int(header[2])
                if size < 0:
                    raise ValueError
                start = end + 1
                raw = data[start : start + size]
                if len(raw) != size:
                    raise ValueError
            except (ValueError, IndexError) as error:
                raise PluginFailed(UNREADABLE) from error
            if hashlib.sha1(b"commit %d\0" % len(raw) + raw).hexdigest() != sha and (  # noqa: S324
                hashlib.sha256(b"commit %d\0" % len(raw) + raw).hexdigest() != sha
            ):
                raise PluginFailed(f"The host sent bytes that are not commit {sha}")
            raw_by[sha] = raw
            pos = start + size + 1
        mapping: dict[str, str] = {}
        for sha in order:
            raw = raw_by[sha]
            old_parents = parents_by[sha]
            new_parents = [mapping.get(parent, parent).encode() for parent in old_parents]
            if [p.decode() for p in new_parents] == old_parents and verify_commit(raw, private_key):
                mapping[sha] = sha
                continue
            tree, _old, other, message = _split_commit(raw)
            unsigned = (
                b"\n".join([tree, *(b"parent " + parent for parent in new_parents), *other])
                + b"\n\n"
                + message
            )
            signed = sign_commit(unsigned, private_key)
            written = (await ask(["hash-object", "-t", "commit", "-w", "--stdin"], signed)).strip()
            mapping[sha] = written
        new_head = mapping[order[-1]]
        if (await ask(["rev-parse", f"{new_head}^{{tree}}"])).strip() != (
            await ask(["rev-parse", f"{head}^{{tree}}"])
        ).strip():
            raise PluginFailed("Signing changed a commit's tree")
        try:
            await ask(["update-ref", branch, new_head, head])
        except PluginFailed:
            now = (await ask(["rev-parse", branch])).strip()
            if now == head:
                raise
            head = now
            continue
        return new_head
    raise PluginFailed("The branch kept moving while its commits were being signed")
