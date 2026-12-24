"""Redaction of a request before it is kept in an audit entry (33.2)."""

# System Imports
import hashlib
from pathlib import Path
from typing import Any, Final, cast

# Package Imports
from pydantic import BaseModel, JsonValue, SecretStr

# Local Imports
from udl.plugins.secrets.base import SecretRef

MASK: Final = "<secret>"


def clean_text(text: str) -> str:
    """`text` with lone surrogates replaced, so it can be stored and hashed as UTF-8."""
    return text.encode("utf-8", "replace").decode("utf-8")


_ONE_TIME: Final = frozenset({"token", "link"})
HEAD: Final = 256


def _is_secret(annotation: object) -> bool:
    args = getattr(annotation, "__args__", ())
    return (
        annotation is SecretStr or annotation is SecretRef or SecretStr in args or SecretRef in args
    )


def _is_password(info: Any) -> bool:
    extra: object = info.json_schema_extra
    if not isinstance(extra, dict):
        return False
    hints: object = cast(dict[str, object], extra).get("ui")
    if not isinstance(hints, dict):
        return False
    widget: object = cast(dict[str, object], hints).get("widget")
    return widget == "password"


def _file(path: Path) -> JsonValue:
    try:
        size = path.stat().st_size
    except OSError:
        size = None
    return {"path": str(path), "size": size}


def _value(value: Any, *, max_field: int) -> JsonValue:
    if isinstance(value, (SecretStr, SecretRef)):
        return MASK
    if isinstance(value, BaseModel):
        return _model(value, max_field=max_field)
    if isinstance(value, Path):
        return _file(value)
    if isinstance(value, str):
        value = clean_text(value)
        if len(value) > max_field:
            return {
                "sha256": hashlib.sha256(value.encode("utf-8")).hexdigest(),
                "length": len(value),
                "head": value[:HEAD],
            }
        return value
    if isinstance(value, float):
        return str(value)
    if isinstance(value, (bool, int)) or value is None:
        return value
    if isinstance(value, list):
        items = cast(list[object], value)
        return [_value(one, max_field=max_field) for one in items]
    if isinstance(value, tuple):
        parts = cast(tuple[object, ...], value)
        return [_value(one, max_field=max_field) for one in parts]
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        return {
            clean_text(str(key)): _value(one, max_field=max_field) for key, one in mapping.items()
        }
    return str(value)


def _model(model: BaseModel, *, max_field: int) -> dict[str, JsonValue]:
    out: dict[str, JsonValue] = {}
    for name, info in type(model).model_fields.items():
        value = getattr(model, name, None)
        if (
            _is_secret(info.annotation)
            or _is_password(info)
            or (name in _ONE_TIME and isinstance(value, str) and value)
        ):
            out[name] = MASK
        else:
            out[name] = _value(value, max_field=max_field)
    return out


def redact(request: BaseModel, *, max_field: int = 4096) -> dict[str, JsonValue]:
    """A request as an audit entry keeps it: secrets masked, long strings hashed, files named
    with their size, and floats as strings."""
    return _model(request, max_field=max_field)
