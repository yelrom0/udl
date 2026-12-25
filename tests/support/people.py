"""
-----------
- people.py -
-----------

Shared expectations for the hub's people operations in tests.
"""

# System Imports
from typing import Final

BROWSER_ONLY_OPERATIONS: Final = (
    "create_token",
    "revoke_token",
    "reset_sign_in",
    "revoke_oauth_grant",
    "invite_user",
    "set_hub_admin",
    "enable_user",
)
"""The operations that only a browser session or the server's own key may call."""
