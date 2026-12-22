"""
---------------
- webauthn.py -
---------------

A software WebAuthn authenticator for the passkey tests (32.3): it makes the registration and
authentication responses a browser's authenticator would, signed with a real ES256 or Ed25519
key. Tests can make it lie about the origin, the RP ID or its signature counter, which is how
the server's refusals are exercised.
"""

# System Imports
import base64
import hashlib
import json
import secrets
import struct
from typing import Final, Literal

# Package Imports
import cbor2
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.hazmat.primitives.asymmetric.ec import ECDSA
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from pydantic import JsonValue, TypeAdapter

# Local Imports
from udl.db.models import JsonObject

Algorithm = Literal["ES256", "Ed25519"]
_OPTIONS: TypeAdapter[JsonObject] = TypeAdapter(JsonObject)
_TEXT: TypeAdapter[str] = TypeAdapter(str)


def _text(value: JsonValue | None) -> str:
    return _TEXT.validate_python(value)


def _object(value: JsonValue | None) -> JsonObject:
    return _OPTIONS.validate_python(value)


UP: Final = 0x01
UV: Final = 0x04
AT: Final = 0x40


def b64url(data: bytes) -> str:
    """`data` as unpadded base64url (what WebAuthn's JSON uses)."""
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64url(text: str) -> bytes:
    """The bytes of unpadded (or padded) base64url `text`."""
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class SoftAuthenticator:
    """A WebAuthn authenticator with a software key (ES256 or Ed25519).

    `register()` answers registration options; `authenticate()` answers authentication options.
    Both take the options JSON the server generated, and `origin`, `rp_id`, `user_verified` and
    `sign_count` override what the authenticator claims, so a test can send a wrong origin, a
    wrong RP ID or a counter that went backwards."""

    def __init__(
        self,
        *,
        algorithm: Algorithm = "ES256",
        origin: str = "https://hub.example.com",
        rp_id: str = "hub.example.com",
        sign_count: int = 0,
        user_verified: bool = True,
        credential_id: bytes | None = None,
    ) -> None:
        self.algorithm = algorithm
        self.origin = origin
        self.rp_id = rp_id
        self.sign_count = sign_count
        self.user_verified = user_verified
        self.credential_id = credential_id or secrets.token_bytes(32)
        self._key: ec.EllipticCurvePrivateKey | ed25519.Ed25519PrivateKey = (
            ec.generate_private_key(ec.SECP256R1())
            if algorithm == "ES256"
            else ed25519.Ed25519PrivateKey.generate()
        )

    def _cose_key(self) -> bytes:
        """The credential's public key as a COSE_Key (CBOR)."""
        if isinstance(self._key, ec.EllipticCurvePrivateKey):
            numbers = self._key.public_key().public_numbers()
            return cbor2.dumps(
                {
                    1: 2,  # EC2
                    3: -7,  # ES256
                    -1: 1,  # P-256
                    -2: numbers.x.to_bytes(32, "big"),
                    -3: numbers.y.to_bytes(32, "big"),
                }
            )
        public = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        return cbor2.dumps({1: 1, 3: -8, -1: 6, -2: public})  # OKP, EdDSA, Ed25519

    @staticmethod
    def _options(options: str | JsonObject) -> JsonObject:
        loaded = _OPTIONS.validate_json(options) if isinstance(options, str) else options
        return _OPTIONS.validate_python(loaded)

    @staticmethod
    def _client_data(kind: str, challenge: bytes, origin: str) -> bytes:
        return json.dumps(
            {
                "type": kind,
                "challenge": b64url(challenge),
                "origin": origin,
                "crossOrigin": False,
            },
            separators=(",", ":"),
        ).encode("utf-8")

    def _flags(self, *, attested: bool, user_verified: bool | None) -> int:
        verified = self.user_verified if user_verified is None else user_verified
        flags = UP | (UV if verified else 0)
        return flags | (AT if attested else 0)

    def register(
        self,
        options: str | JsonObject,
        *,
        origin: str | None = None,
        rp_id: str | None = None,
        user_verified: bool | None = None,
        sign_count: int | None = None,
        transports: list[str] | None = None,
    ) -> JsonObject:
        """The credential response a browser's authenticator gives to registration options."""
        parsed = self._options(options)
        challenge = unb64url(_text(parsed["challenge"]))
        claimed_rp_id = rp_id if rp_id is not None else _text(_object(parsed["rp"])["id"])
        claimed_origin = origin if origin is not None else self.origin
        count = self.sign_count if sign_count is None else sign_count
        rp_hash = hashlib.sha256(claimed_rp_id.encode("utf-8")).digest()
        auth_data = (
            rp_hash
            + bytes([self._flags(attested=True, user_verified=user_verified)])
            + struct.pack(">I", count)
            + b"\x00" * 16  # AAGUID
            + struct.pack(">H", len(self.credential_id))
            + self.credential_id
            + self._cose_key()
        )
        attestation = cbor2.dumps({"fmt": "none", "attStmt": {}, "authData": auth_data})
        client_data = self._client_data("webauthn.create", challenge, claimed_origin)
        return _OPTIONS.validate_python(
            {
                "id": b64url(self.credential_id),
                "rawId": b64url(self.credential_id),
                "type": "public-key",
                "response": {
                    "clientDataJSON": b64url(client_data),
                    "attestationObject": b64url(attestation),
                    "transports": transports or ["internal"],
                },
            }
        )

    def authenticate(
        self,
        options: str | JsonObject,
        *,
        origin: str | None = None,
        rp_id: str | None = None,
        user_verified: bool | None = None,
        sign_count: int | None = None,
    ) -> JsonObject:
        """The assertion a browser's authenticator gives to authentication options."""
        parsed = self._options(options)
        challenge = unb64url(_text(parsed["challenge"]))
        claimed_rp_id = rp_id if rp_id is not None else _text(parsed["rpId"])
        claimed_origin = origin if origin is not None else self.origin
        count = self.sign_count + 1 if sign_count is None else sign_count
        self.sign_count = count
        rp_hash = hashlib.sha256(claimed_rp_id.encode("utf-8")).digest()
        auth_data = (
            rp_hash
            + bytes([self._flags(attested=False, user_verified=user_verified)])
            + struct.pack(">I", count)
        )
        client_data = self._client_data("webauthn.get", challenge, claimed_origin)
        signed = auth_data + hashlib.sha256(client_data).digest()
        if isinstance(self._key, ec.EllipticCurvePrivateKey):
            signature = self._key.sign(signed, ECDSA(hashes.SHA256()))
        else:
            signature = self._key.sign(signed)
        return _OPTIONS.validate_python(
            {
                "id": b64url(self.credential_id),
                "rawId": b64url(self.credential_id),
                "type": "public-key",
                "response": {
                    "clientDataJSON": b64url(client_data),
                    "authenticatorData": b64url(auth_data),
                    "signature": b64url(signature),
                },
            }
        )
