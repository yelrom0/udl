"""
-------------
- errors.py -
-------------

The UDLError hierarchy: every error udl raises on purpose
"""

# System Imports
from enum import StrEnum
from typing import ClassVar

# Package Imports
from pydantic import BaseModel, ConfigDict

WORKSPACE_NOT_ALLOWED_HINT = (
    "Send `X-UDL-Workspace` (CLI: `--workspace NAME`) with a workspace this token is for."
)


class ErrorCode(StrEnum):
    """A stable, machine-readable code for each error type."""

    UDL_ERROR = "udl_error"
    CONFIG_ERROR = "config_error"
    PLUGIN_ERROR = "plugin_error"
    PLUGIN_FAILED = "plugin_failed"
    OVER_CAP = "over_cap"
    DATABASE_ERROR = "database_error"
    AUDIT_ANSWER_WITHHELD = "audit_answer_withheld"
    DUPLICATE_KEY = "duplicate_key"
    CONFLICT = "conflict"
    DOWNLOAD_ERROR = "download_error"
    UNSUPPORTED_URL = "unsupported_url"
    EXTRACTION_FAILED = "extraction_failed"
    AUTH_REQUIRED = "auth_required"
    RATE_LIMITED = "rate_limited"
    NETWORK_ERROR = "network_error"
    NOT_FOUND = "not_found"
    TOOL_UNAVAILABLE = "tool_unavailable"
    NO_STRATEGY_FOUND = "no_strategy_found"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"
    DOES_NOT_EXIST = "does_not_exist"
    NOT_ALLOWED = "not_allowed"
    OWNER_MAY_NOT = "owner_may_not"
    UNAUTHORIZED = "unauthorized"
    SECRET_STORE_ERROR = "secret_store_error"  # noqa: S105 - (a code, not a secret)
    MISSING_SECRET = "missing_secret"  # noqa: S105 - (a code, not a secret)
    TEMPLATE_FAILED = "template_failed"
    GATE_CAPPED = "gate_capped"
    REAUTH_REQUIRED = "reauth_required"
    INVALID_FILTER = "invalid_filter"
    ALREADY_EXISTS = "already_exists"
    ACTION_FAILED = "action_failed"
    IN_USE = "in_use"
    AMBIGUOUS_ACCOUNT = "ambiguous_account"
    CHALLENGE_REQUIRED = "challenge_required"
    PROVIDER_UNAVAILABLE = "provider_unavailable"
    LOGIN_BY_HAND = "login_by_hand"
    REQUEST_TOO_LARGE = "request_too_large"
    SERVER_BUSY = "server_busy"
    CONFIRMATION_REQUIRED = "confirmation_required"


class ErrorInfo(BaseModel):
    """A UDLError as data, for API / MCP responses and --json output."""

    model_config = ConfigDict(frozen=True)

    code: ErrorCode
    message: str
    hint: str | None = None
    tool: str | None = None
    retry_after: float | None = None  # seconds, for rate_limited


class UDLError(Exception):
    """Base class for every error udl raises on purpose. `hint` tells the user what to do next.
    `retryable` means that doing the same again later may work (is_retryable() says so of any
    error: the action runner and the watchers try again after those)."""

    code: ClassVar[ErrorCode] = ErrorCode.UDL_ERROR
    retryable: ClassVar[bool] = False

    def __init__(
        self, message: str, *, hint: str | None = None, exit_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.message = message
        self.hint = hint
        self.exit_code = exit_code

    def to_info(self) -> ErrorInfo:
        return ErrorInfo(code=self.code, message=self.message, hint=self.hint)


class RequestTooLarge(UDLError):
    """A request's body is larger than this route allows."""

    code = ErrorCode.REQUEST_TOO_LARGE


class ServerBusy(UDLError):
    """Too much request body is being held right now; retry shortly."""

    code = ErrorCode.SERVER_BUSY
    retryable = True


class ConfigError(UDLError):
    """The config file or UDL_* environment variables are invalid."""

    code = ErrorCode.CONFIG_ERROR


class PluginError(UDLError):
    """A plugin could not be loaded or is misconfigured."""

    code = ErrorCode.PLUGIN_ERROR


class PluginFailed(PluginError):
    """A plugin's own code failed while it was taking part in a download (a bug in it), so the
    download stops: trying other downloaders would fail the same way."""

    code = ErrorCode.PLUGIN_FAILED


class OverCap(PluginFailed):
    """A capped run the kernel stopped at its memory cap (27.12): the program did not fail, it
    used more than it was allowed, so what went wrong is the cap and not the program."""

    code = ErrorCode.OVER_CAP


class DatabaseError(UDLError):
    """A database plugin failed."""

    code = ErrorCode.DATABASE_ERROR


class AuditAnswerWithheld(DatabaseError):
    """An AI's read answer was withheld because its audit entry could not be written."""

    code = ErrorCode.AUDIT_ANSWER_WITHHELD


class DuplicateKey(DatabaseError):
    """A record has a unique key (e.g. a name) that another record of its kind already has."""

    code = ErrorCode.DUPLICATE_KEY


class Conflict(DatabaseError):
    """A write would overwrite a record that may not be overwritten (an append-only audit
    entry), or would reuse one of its keys."""

    code = ErrorCode.CONFLICT


class DownloadError(UDLError):
    """A downloader failed on a URL.

    The class flags tell the resolver how to react (the error taxonomy in
    planning/archive/01-core.md): `counts_against_strategy` marks the stored strategy as failing,
    and `retryable` means the same tool may succeed if tried again later.
    """

    code = ErrorCode.DOWNLOAD_ERROR
    counts_against_strategy: ClassVar[bool] = True

    def __init__(self, message: str, *, tool: str | None = None, hint: str | None = None) -> None:
        super().__init__(message, hint=hint)
        self.tool = tool

    def to_info(self) -> ErrorInfo:
        return super().to_info().model_copy(update={"tool": self.tool})


class UnsupportedURL(DownloadError):
    """The tool does not handle this URL. Try the next candidate."""

    code = ErrorCode.UNSUPPORTED_URL


class ExtractionFailed(DownloadError):
    """The tool handles this site but could not find the media. Try the next candidate."""

    code = ErrorCode.EXTRACTION_FAILED


class AuthRequired(DownloadError):
    """The site needs a login (401/403, "sign in" messages). Retry with cookies, then a browser."""

    code = ErrorCode.AUTH_REQUIRED


class ChallengeRequired(AuthRequired):
    """A page waits behind an anti-bot check that nobody passed: its fetch said not to ask
    (person: fail), or it waited longer than [fetch] challenge_expiry (the hint says how to pass
    it: `udl fetch solve`)."""

    code = ErrorCode.CHALLENGE_REQUIRED


class RateLimited(DownloadError):
    """The site is throttling requests. Back off (see `retry_after`), then retry the same tool."""

    code = ErrorCode.RATE_LIMITED
    counts_against_strategy = False
    retryable = True

    def __init__(
        self,
        message: str,
        *,
        retry_after: float | None = None,
        tool: str | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message, tool=tool, hint=hint)
        self.retry_after = retry_after

    def to_info(self) -> ErrorInfo:
        return super().to_info().model_copy(update={"retry_after": self.retry_after})


class NetworkError(DownloadError):
    """A connection problem rather than a problem with the strategy. Retry with backoff."""

    code = ErrorCode.NETWORK_ERROR
    counts_against_strategy = False
    retryable = True


class NotFound(DownloadError):
    """The content is gone (e.g. 404), not the strategy. Stop trying."""

    code = ErrorCode.NOT_FOUND
    counts_against_strategy = False


class ToolUnavailable(DownloadError):
    """The tool's binary or package is missing. Skip it."""

    code = ErrorCode.TOOL_UNAVAILABLE
    counts_against_strategy = False


class NoStrategyFound(UDLError):
    """Every candidate tool failed on a URL."""

    code = ErrorCode.NO_STRATEGY_FOUND


class Cancelled(UDLError):
    """The download was cancelled (by the user, or because udl is stopping).

    Not a DownloadError, so code that tries the next tool after a failure stops instead.
    """

    code = ErrorCode.CANCELLED


class Interrupted(UDLError):
    """udl stopped (e.g. it was killed) before a download it had queued or started ended."""

    code = ErrorCode.INTERRUPTED


class DoesNotExist(UDLError):
    """What was asked for (a download job, a site) does not exist."""

    code = ErrorCode.DOES_NOT_EXIST

    def __init__(
        self,
        message: str,
        *,
        hint: str | None = None,
        exit_code: int | None = None,
        hidden: bool = False,
    ) -> None:
        super().__init__(message, hint=hint, exit_code=exit_code)
        self.hidden = hidden


class ConfirmationRequired(UDLError):
    """The signed-in person must confirm it is them before this change."""

    code = ErrorCode.CONFIRMATION_REQUIRED


class NotAllowed(UDLError):
    """What was asked is not allowed: e.g. an output dir outside api.allowed_output_roots (the
    API, the MCP server), or writing to a read-only database."""

    code = ErrorCode.NOT_ALLOWED


class GateCapped(NotAllowed):
    """A gate hit its time or memory cap: it ran and was stopped by its limit."""

    code = ErrorCode.GATE_CAPPED


class OwnerMayNot(NotAllowed):
    """An agent or automation's own access allows this, but its owner's does not (57.4)."""

    code = ErrorCode.OWNER_MAY_NOT


class Unauthorized(NotAllowed):
    """A request to the API (or the MCP server it serves) without the API key it needs."""

    code = ErrorCode.UNAUTHORIZED


class SecretStoreError(UDLError):
    """The secret store failed (e.g. the keyring is locked, or its file cannot be read)."""

    code = ErrorCode.SECRET_STORE_ERROR


class MissingSecretError(SecretStoreError):
    """The secret store has no secret with that reference."""

    code = ErrorCode.MISSING_SECRET


class TemplateFailed(ConfigError):
    """A template (an action's arguments, an AI prompt) cannot be rendered: it is not a template,
    names what the event does not have, or tries what the sandbox refuses."""

    code = ErrorCode.TEMPLATE_FAILED


class InvalidFilter(ConfigError):
    """A filter (a subscription's) does not parse, or does not fit its event types: it names a
    field they lack, or compares a field with what it cannot be."""

    code = ErrorCode.INVALID_FILTER


class AlreadyExists(UDLError):
    """What was asked to be made has a name that is taken (an account's), or that is kept for
    udl's own (a subscription named schedule:<name>, which belongs to that schedule)."""

    code = ErrorCode.ALREADY_EXISTS


class AmbiguousAccount(UDLError):
    """An integration's operation was asked for without saying which account, while the
    integration has several (the hint names them)."""

    code = ErrorCode.AMBIGUOUS_ACCOUNT


class InUse(UDLError):
    """What was asked to be deleted is used by something else (an action a subscription runs)."""

    code = ErrorCode.IN_USE


class ActionFailed(UDLError):
    """An action's run failed. `may_retry` says whether trying again may help (after
    `retry_after` seconds, when the action knows)."""

    code = ErrorCode.ACTION_FAILED

    def __init__(
        self,
        message: str,
        *,
        retryable: bool = False,
        retry_after: float | None = None,
        hint: str | None = None,
    ) -> None:
        super().__init__(message, hint=hint)
        self.may_retry = retryable
        self.retry_after = retry_after

    def to_info(self) -> ErrorInfo:
        return super().to_info().model_copy(update={"retry_after": self.retry_after})


def is_retryable(error: BaseException) -> bool:
    """Whether doing again what failed with `error` may work."""
    if isinstance(error, ActionFailed):
        return error.may_retry
    return isinstance(error, UDLError) and type(error).retryable


class ReauthRequired(UDLError):
    """An account's credentials are refused or missing (its access was taken back, or has
    expired): it has to be connected again."""

    code = ErrorCode.REAUTH_REQUIRED


class ProviderUnavailable(UDLError):
    """An AI provider does not answer: it is not running, or nothing is at its URL.

    The hint names its URL or the `command` that starts it. Trying again later may work (the
    provider may be started, or come back), so it is retryable.
    """

    code = ErrorCode.PROVIDER_UNAVAILABLE
    retryable = True


def _classes(cls: type[UDLError]) -> list[type[UDLError]]:
    return [cls, *(sub for child in cls.__subclasses__() for sub in _classes(child))]


def error_from_info(info: ErrorInfo) -> UDLError:
    """The error that `info` describes (e.g. a probe result's error), to raise or react to."""
    cls = next((c for c in _classes(UDLError) if c.code == info.code), UDLError)
    if issubclass(cls, RateLimited):
        return cls(info.message, retry_after=info.retry_after, tool=info.tool, hint=info.hint)
    if issubclass(cls, DownloadError):
        return cls(info.message, tool=info.tool, hint=info.hint)
    return cls(info.message, hint=info.hint)
