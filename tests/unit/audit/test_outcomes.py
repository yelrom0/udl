"""What an audit entry's outcome says about a failed call, and what a hidden miss says."""

from __future__ import annotations

from typing import Final

import pytest
from pydantic import TypeAdapter, ValidationError

from udl.audit.models import AuditOutcome
from udl.audit.writer import outcome_and_code
from udl.errors import DoesNotExist, ErrorCode, UDLError

EXPECTED: Final[dict[ErrorCode, AuditOutcome]] = {
    ErrorCode.UDL_ERROR: AuditOutcome.FAILED,
    ErrorCode.CONFIG_ERROR: AuditOutcome.FAILED,
    ErrorCode.PLUGIN_ERROR: AuditOutcome.FAILED,
    ErrorCode.PLUGIN_FAILED: AuditOutcome.FAILED,
    ErrorCode.OVER_CAP: AuditOutcome.FAILED,
    ErrorCode.DATABASE_ERROR: AuditOutcome.FAILED,
    ErrorCode.AUDIT_ANSWER_WITHHELD: AuditOutcome.FAILED,
    ErrorCode.DUPLICATE_KEY: AuditOutcome.FAILED,
    ErrorCode.CONFLICT: AuditOutcome.REFUSED,
    ErrorCode.DOWNLOAD_ERROR: AuditOutcome.FAILED,
    ErrorCode.UNSUPPORTED_URL: AuditOutcome.FAILED,
    ErrorCode.EXTRACTION_FAILED: AuditOutcome.FAILED,
    ErrorCode.AUTH_REQUIRED: AuditOutcome.FAILED,
    ErrorCode.RATE_LIMITED: AuditOutcome.FAILED,
    ErrorCode.NETWORK_ERROR: AuditOutcome.FAILED,
    ErrorCode.NOT_FOUND: AuditOutcome.NOT_FOUND,
    ErrorCode.TOOL_UNAVAILABLE: AuditOutcome.FAILED,
    ErrorCode.NO_STRATEGY_FOUND: AuditOutcome.FAILED,
    ErrorCode.CANCELLED: AuditOutcome.FAILED,
    ErrorCode.INTERRUPTED: AuditOutcome.FAILED,
    ErrorCode.DOES_NOT_EXIST: AuditOutcome.NOT_FOUND,
    ErrorCode.NOT_ALLOWED: AuditOutcome.REFUSED,
    ErrorCode.OWNER_MAY_NOT: AuditOutcome.FAILED,
    ErrorCode.UNAUTHORIZED: AuditOutcome.REFUSED,
    ErrorCode.SECRET_STORE_ERROR: AuditOutcome.FAILED,
    ErrorCode.MISSING_SECRET: AuditOutcome.FAILED,
    ErrorCode.TEMPLATE_FAILED: AuditOutcome.FAILED,
    ErrorCode.GATE_CAPPED: AuditOutcome.FAILED,
    ErrorCode.REAUTH_REQUIRED: AuditOutcome.FAILED,
    ErrorCode.INVALID_FILTER: AuditOutcome.REFUSED,
    ErrorCode.ALREADY_EXISTS: AuditOutcome.REFUSED,
    ErrorCode.ACTION_FAILED: AuditOutcome.FAILED,
    ErrorCode.IN_USE: AuditOutcome.REFUSED,
    ErrorCode.AMBIGUOUS_ACCOUNT: AuditOutcome.FAILED,
    ErrorCode.CHALLENGE_REQUIRED: AuditOutcome.FAILED,
    ErrorCode.PROVIDER_UNAVAILABLE: AuditOutcome.FAILED,
    ErrorCode.LOGIN_BY_HAND: AuditOutcome.FAILED,
    ErrorCode.REQUEST_TOO_LARGE: AuditOutcome.FAILED,
    ErrorCode.SERVER_BUSY: AuditOutcome.FAILED,
    ErrorCode.CONFIRMATION_REQUIRED: AuditOutcome.FAILED,
}


def _error_with(code: ErrorCode) -> UDLError:
    error = UDLError("test")
    object.__setattr__(error, "code", code)
    return error


def test_every_error_code_has_its_written_outcome() -> None:
    assert set(EXPECTED) == set(ErrorCode)
    for code, expected in EXPECTED.items():
        error = _error_with(code)
        outcome, got = outcome_and_code(error)
        assert outcome is expected, code
        assert got is code


def test_a_hidden_does_not_exist_is_refused() -> None:
    outcome, code = outcome_and_code(DoesNotExist("not there", hidden=True))
    assert outcome is AuditOutcome.REFUSED
    assert code is ErrorCode.DOES_NOT_EXIST


def test_a_validation_error_is_refused() -> None:
    with pytest.raises(ValidationError) as caught:
        TypeAdapter(int).validate_python("x")
    assert outcome_and_code(caught.value) == (AuditOutcome.REFUSED, ErrorCode.UDL_ERROR)


def test_hidden_is_not_in_the_answer_hint_repr_or_error_body() -> None:
    error = DoesNotExist("There is nothing called that here", hint="It may not exist", hidden=True)
    assert error.hidden is True
    assert "hidden" not in str(error)
    assert "hidden" not in repr(error)
    info = error.to_info()
    assert "hidden" not in info.model_dump()
    assert "hidden" not in info.model_dump_json()
    assert info.hint == "It may not exist"
    assert DoesNotExist("x").hidden is False
