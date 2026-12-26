"""Redaction of a request before it is kept in an audit entry (33.2)."""

# System Imports
import hashlib
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final, TypeIs

# Package Imports
from pydantic import BaseModel, JsonValue, SecretStr
from pydantic.fields import FieldInfo

# Local Imports
from udl.people.records import TOKEN_PREFIX
from udl.people.tokens import PREFIX_LENGTH
from udl.plugins.secrets.base import SecretRef

MASK: Final = "<secret>"


def clean_text(text: str) -> str:
    """`text` with lone surrogates replaced, so it can be stored and hashed as UTF-8."""
    return text.encode("utf-8", "replace").decode("utf-8")


_ONE_TIME: Final = frozenset({"token", "link"})
HEAD: Final = 256

_PAT_PREFIX_CHARS: Final = PREFIX_LENGTH - len(TOKEN_PREFIX)
_TOKEN_SHAPES: Final = re.compile(
    rf"udl_(?:oat|ort|agent|chat)_[A-Za-z0-9_-]{{8,}}"
    rf"|udl_pat_[A-Za-z0-9_-]{{{_PAT_PREFIX_CHARS + 1},}}"
    r"|github_pat_[A-Za-z0-9_]{20,}"
    r"|gh[pousr]_[A-Za-z0-9]{20,}"
    r"|sk-(?:ant-)?[A-Za-z0-9_-]{20,}"
    r"|xox[abprs]-[A-Za-z0-9-]{10,}"
    r"|AKIA[0-9A-Z]{16}"
    r"|AIza[0-9A-Za-z_-]{35}"
    r"|ya29\.[A-Za-z0-9_-]+"
    r"|eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+"
    r"|(?i:\bBearer\s+[A-Za-z0-9._~+/-]{8,}=*)"
)


def mask_secrets(text: str, secrets: Sequence[str] = ()) -> str:
    """`text` with the secret-store values and well-known token shapes in it masked."""
    for secret in secrets:
        if secret and secret in text:
            text = text.replace(secret, MASK)
    return _TOKEN_SHAPES.sub(MASK, text)


def mask_json(value: JsonValue, secrets: Sequence[str] = ()) -> JsonValue:
    """`value` with secrets masked in every string it holds."""
    if isinstance(value, str):
        return mask_secrets(value, secrets)
    if isinstance(value, list):
        return [mask_json(one, secrets) for one in value]
    if isinstance(value, dict):
        return {
            mask_secrets(str(key), secrets): mask_json(one, secrets) for key, one in value.items()
        }
    return value


def _is_object_dict(value: object) -> TypeIs[dict[object, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeIs[list[object]]:
    return isinstance(value, list)


def _is_tuple(value: object) -> TypeIs[tuple[object, ...]]:
    return isinstance(value, tuple)


def _is_secret(annotation: object) -> bool:
    args = getattr(annotation, "__args__", ())
    return (
        annotation is SecretStr or annotation is SecretRef or SecretStr in args or SecretRef in args
    )


def _is_password(info: FieldInfo) -> bool:
    extra: object = info.json_schema_extra
    if not _is_object_dict(extra):
        return False
    hints: object = extra.get("ui")
    if not _is_object_dict(hints):
        return False
    widget: object = hints.get("widget")
    return widget == "password"


def _file(path: Path) -> JsonValue:
    try:
        size = path.stat().st_size
    except OSError:
        size = None
    return {"path": str(path), "size": size}


def _value(value: object, *, max_field: int | None, secrets: Sequence[str] = ()) -> JsonValue:
    if isinstance(value, (SecretStr, SecretRef)):
        return MASK
    if isinstance(value, BaseModel):
        return _model(value, max_field=max_field, secrets=secrets)
    if isinstance(value, Path):
        return _file(value)
    if isinstance(value, str):
        value = mask_secrets(clean_text(value), secrets)
        if max_field is not None and len(value) > max_field:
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
    if _is_list(value):
        return [_value(one, max_field=max_field, secrets=secrets) for one in value]
    if _is_tuple(value):
        return [_value(one, max_field=max_field, secrets=secrets) for one in value]
    if _is_object_dict(value):
        return {
            mask_secrets(clean_text(str(key)), secrets): _value(
                one, max_field=max_field, secrets=secrets
            )
            for key, one in value.items()
        }
    return str(value)


def redact_string(
    value: str, *, max_field: int | None = 4096, secrets: Sequence[str] = ()
) -> JsonValue:
    """A string as an audit entry keeps it: cleaned, secrets masked, long strings hashed unless
    `max_field` is None (contents are kept whole)."""
    return _value(value, max_field=max_field, secrets=secrets)


def redact_object(
    value: Mapping[str, object], *, max_field: int | None = 4096, secrets: Sequence[str] = ()
) -> dict[str, JsonValue]:
    """An object of plain values as an audit entry keeps it: keys and strings cleaned and
    secrets masked, long strings hashed, floats as strings."""
    out: dict[str, JsonValue] = {}
    for key, item in value.items():
        out[mask_secrets(clean_text(str(key)), secrets)] = _value(
            item, max_field=max_field, secrets=secrets
        )
    return out


def _model(
    model: BaseModel, *, max_field: int | None, secrets: Sequence[str] = ()
) -> dict[str, JsonValue]:
    out: dict[str, JsonValue] = {}
    for name, info in type(model).model_fields.items():
        value: object = getattr(model, name, None)
        if (
            _is_secret(info.annotation)
            or _is_password(info)
            or (name in _ONE_TIME and isinstance(value, str) and value)
        ):
            out[name] = MASK
        else:
            out[name] = _value(value, max_field=max_field, secrets=secrets)
    return out


def redact(
    request: BaseModel, *, max_field: int | None = 4096, secrets: Sequence[str] = ()
) -> dict[str, JsonValue]:
    """A request as an audit entry keeps it: secrets masked, long strings hashed, files named
    with their size, and floats as strings."""
    return _model(request, max_field=max_field, secrets=secrets)
