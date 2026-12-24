"""
-------------
- records.py -
-------------

The web UI's own records: a browser's session and a one-time pairing code. Both are runtime
records, kept on the primary connection and never synced; only the HMAC of the token or code
is stored, keyed by the server's api.api_key, so changing the key ends every session and code.
"""

# System Imports
from datetime import UTC, datetime, timedelta

# Package Imports
from pydantic import AwareDatetime, Field

# Local Imports
from udl.db.models import JsonObject
from udl.db.records import Record, RecordScope, SyncRule
from udl.people.records import PreferenceKey


class WebSession(Record):
    """A browser signed in to the web UI: the HMAC of its session token, what it is, and when
    it was last used and expires."""

    kind = "web_session"
    indexed = ("hash", "expires_at")
    unique = (("hash",),)
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    hash: str
    label: str = Field(default="unknown browser", max_length=80)
    expires_at: AwareDatetime
    last_seen_at: AwareDatetime

    @classmethod
    def example(cls) -> WebSession:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        return cls.model_validate(
            {
                "hash": "0" * 64,
                "label": "Firefox on Linux",
                "expires_at": now + timedelta(hours=720),
                "last_seen_at": now,
            }
        )


class UIPreference(Record):
    """What the owner's browser remembers about the web UI (45.6): the owner's own preferences
    (the hub's key, a paired browser, or a udl without people), on the primary connection."""

    kind = "ui_preference"
    indexed = ("key",)
    unique = (("key",),)
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    key: PreferenceKey
    value: JsonObject = Field(default_factory=dict)

    @classmethod
    def example(cls) -> UIPreference:
        return cls(key="menu.favourites", value={"entries": ["sites"]})


class WebPairing(Record):
    """A one-time pairing code for a new browser: the HMAC of the code and when it expires."""

    kind = "web_pairing"
    indexed = ("hash", "expires_at")
    unique = (("hash",),)
    scope = RecordScope.RUNTIME
    sync = SyncRule.NEVER

    hash: str
    expires_at: AwareDatetime

    @classmethod
    def example(cls) -> WebPairing:
        now = datetime(2026, 1, 1, tzinfo=UTC)
        return cls.model_validate({"hash": "1" * 64, "expires_at": now + timedelta(minutes=5)})
