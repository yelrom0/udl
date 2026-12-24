"""Redaction of requests for the audit log (33.2)."""

# System Imports
from pathlib import Path
from typing import Any, cast

# Package Imports
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import BaseModel, Field, JsonValue, SecretStr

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


def _all_operations() -> list[Any]:
    # Local Imports
    from udl.core.operations import operations
    from udl.hub.operations import hub_operations
    from udl.plugins.apps.orch.plugin import Orch

    return [*operations().values(), *hub_operations().values(), *Orch.operations()]


def _secret_field(annotation: object, info: Any) -> bool:
    extra: object = info.json_schema_extra
    if not isinstance(extra, dict):
        return False
    hints: object = cast(dict[str, object], extra).get("ui")
    if not isinstance(hints, dict):
        return False
    widget: object = cast(dict[str, object], hints).get("widget")
    args = getattr(annotation, "__args__", ())
    return (
        annotation is SecretStr
        or annotation is SecretRef
        or SecretStr in args
        or SecretRef in args
        or widget == "password"
    )


@given(st.text(min_size=1, max_size=32))
@settings(max_examples=10)
def test_every_request_model_masks_its_secret_fields_and_bounds_long_text(text: str) -> None:
    long = text * 300
    for op in _all_operations():
        for name, info in op.request.model_fields.items():
            model = op.request.model_construct(**{name: long})
            out = redact(model)
            if _secret_field(info.annotation, info):
                assert out[name] == MASK, (op.name, name)
            elif info.annotation is str:
                value = out[name]
                if len(long) > 4096:
                    assert isinstance(value, dict), (op.name, name)
                    mapping = cast(dict[str, JsonValue], value)
                    assert mapping["length"] == len(long), (op.name, name)
                    assert mapping["head"] == long[:256], (op.name, name)
                else:
                    assert value == long, (op.name, name)


def test_every_response_model_masks_its_secret_fields() -> None:
    raw = "hunter2-secret-value"
    checked = 0
    for op in _all_operations():
        response = op.response
        if not (isinstance(response, type) and issubclass(response, BaseModel)):
            continue
        for name, info in response.model_fields.items():
            if not _secret_field(info.annotation, info) and name not in {"token", "link"}:
                continue
            model = response.model_construct()
            object.__setattr__(model, name, raw)
            out = redact(model)
            assert out[name] == MASK, (op.name, name)
            assert raw not in str(out), (op.name, name)
            checked += 1
    assert checked > 0
