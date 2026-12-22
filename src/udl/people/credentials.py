"""
---------------
- credentials -
---------------

Checking a person's TOTP credential (32.2): an unconfirmed credential is confirmed by its first
good code, and every later good code advances `last_step` so it cannot be replayed.
"""

# System Imports
from datetime import datetime

# Local Imports
from udl.auth.totp import verify_totp
from udl.people.records import TotpCredential


def check_totp(
    credential: TotpCredential,
    secret: str,
    code: str,
    *,
    at: datetime | None = None,
) -> TotpCredential | None:
    """`credential` with its confirmation or `last_step` updated on a good code, else None."""
    if not credential.confirmed:
        step = verify_totp(secret, code, at=at)
        if step is None:
            return None
        return credential.model_copy(update={"confirmed": True, "last_step": step})
    step = verify_totp(secret, code, at=at, last_step=credential.last_step)
    if step is None:
        return None
    return credential.model_copy(update={"last_step": step})
