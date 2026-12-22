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
from udl.auth.recovery import use_recovery_code as match_recovery_code
from udl.auth.totp import verify_totp
from udl.db.manager import DBManager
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


async def consume_totp(
    db: DBManager,
    credential: TotpCredential,
    secret: str,
    code: str,
    *,
    at: datetime | None = None,
) -> TotpCredential | None:
    """Confirm or advance `credential` with a good TOTP `code`, written only if the stored
    credential is still the one read: two sign-ins at once cannot use the same step."""
    updated = check_totp(credential, secret, code, at=at)
    if updated is None:
        return None
    if not await db.swap_record(credential, updated):
        return None
    return updated


async def consume_recovery_code(
    db: DBManager, credential: TotpCredential, code: str
) -> TotpCredential | None:
    """Use a recovery `code`, writing the remaining hashes only if the stored credential is
    still the one read: two sign-ins at once cannot use the same code."""
    remaining, matched = match_recovery_code(code, credential.recovery_hashes)
    if not matched:
        return None
    updated = credential.model_copy(update={"recovery_hashes": remaining})
    if not await db.swap_record(credential, updated):
        return None
    return updated
