"""
---------
- records.py -
---------

The records of runner sign-ins (62.12): one harness sign-in on one machine, in its own folder
under `~/.local/share/udl/sign-ins/<harness>/<name>`, and what the harness itself last said of
it (whether it is signed in, the account and the plan).
"""

# Local Imports
from udl.db.records import Name, Record, SignInName


class SignIn(Record):
    """A harness sign-in on a machine (62.12): its folder and what the harness says of it.

    The built-in `Default` sign-in is not a record: it is the harness's present folder and
    settings, and it is what a machine has before any named sign-in is made."""

    kind = "sign_in"
    indexed = ("machine", "harness", "name")
    unique = (("machine", "harness", "name"),)

    machine: Name
    """The host it is on."""
    harness: Name
    """The runner plugin (`claude-code`, `codex`, `opencode`)."""
    name: SignInName
    """What it is called (`Work`, `Personal Plan`)."""
    folder: str
    """Its own folder: `~/.local/share/udl/sign-ins/<harness>/<name>`, made by udl."""
    signed_in: bool = False
    """What the harness last said: whether this folder holds a working sign-in."""
    account: str = ""
    """The account the harness says it is signed in as (empty when unknown)."""
    plan: str = ""
    """The plan the harness says it is on (empty when unknown)."""

    @classmethod
    def example(cls) -> SignIn:
        return cls(
            machine="local",
            harness="claude-code",
            name="Work Plan",
            folder="/home/someone/.local/share/udl/sign-ins/claude-code/Work Plan",
            signed_in=True,
            account="work@example.com",
            plan="Max",
        )
