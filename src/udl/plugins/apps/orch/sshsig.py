"""OpenSSH sshsig signatures for git commits (PROTOCOL.sshsig, namespace `git`, sha512)."""

from __future__ import annotations

import base64
import hashlib
import struct
from typing import Final

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

MAGIC: Final = b"SSHSIG"
NAMESPACE: Final = b"git"
HASH_ALGORITHM: Final = b"sha512"


def _string(data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + data


def generate_key() -> tuple[bytes, str]:
    """A new Ed25519 key: its OpenSSH private key bytes and its public key line."""
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    )
    public = key.public_key().public_bytes(
        serialization.Encoding.OpenSSH, serialization.PublicFormat.OpenSSH
    )
    return private, public.decode("ascii")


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
    return "\n".join(
        ["-----BEGIN SSH SIGNATURE-----", *lines, "-----END SSH SIGNATURE-----"]
    )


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
        if line.startswith(b"gpgsig "):
            skip = True
            continue
        headers.append(line)
    # The signature is over the commit without its gpgsig header.
    unsigned = b"\n".join(headers) + b"\n\n" + message
    signature = sign_bytes(unsigned, private_key).encode("ascii")
    sig_lines = signature.split(b"\n")
    gpgsig = b"\n".join([b"gpgsig " + sig_lines[0], *(b" " + one for one in sig_lines[1:])])
    return b"\n".join([*headers, gpgsig]) + b"\n\n" + message
