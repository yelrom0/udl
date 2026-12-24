"""Redaction of requests for the audit log (33.2)."""

# System Imports
from pathlib import Path
from typing import Any

# Package Imports
from pydantic import BaseModel, Field, SecretStr

# Local Imports
from udl.audit.redact import MASK, redact
from udl.plugins.secrets.base import SecretRef


class Sample(BaseModel):
    password: SecretStr
    token: SecretRef
    text: str
    note: str
    path: Path
    number: float


def test_a_request_is_redacted(tmp_path: Path) -> None:
    path = tmp_path / "a.txt"
    path.write_text("hello")
    sample = Sample(
        password=SecretStr("hunter2"),
        token=SecretRef.of("hub", "auth", "alice"),
        text="short",
        note="x" * 5000,
        path=path,
        number=1.5,
    )
    out: dict[str, Any] = redact(sample)
    assert out["password"] == MASK
    assert out["token"] == MASK
    assert out["text"] == "short"
    assert out["note"]["length"] == 5000
    assert len(out["note"]["head"]) == 256
    assert out["note"]["sha256"]
    assert out["path"] == {"path": str(path), "size": 5}
    assert out["number"] == "1.5"


def test_a_password_widget_is_masked() -> None:
    class WidgetForm(BaseModel):
        code: str = Field(json_schema_extra={"ui": {"widget": "password"}})

    assert redact(WidgetForm(code="abc"))["code"] == MASK
