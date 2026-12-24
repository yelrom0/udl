"""RFC 8785 canonical JSON for audit hashing: strings, integers, booleans, null, lists, objects."""

import json
import math
from typing import Final, cast

_ALLOWED: Final = (str, int, bool, type(None), list, dict)


def _number(value: int) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _canonical(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return _number(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise TypeError("JCS does not allow non-finite numbers")
        raise TypeError("JCS here only allows integers, not floats")
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        items = cast(list[object], value)
        return "[" + ",".join(_canonical(item) for item in items) + "]"
    if isinstance(value, dict):
        mapping = cast(dict[object, object], value)
        parts: list[str] = []
        for raw_key in sorted(mapping, key=lambda item: _sort_key(str(item))):
            if not isinstance(raw_key, str):
                raise TypeError("JCS object keys must be strings")
            parts.append(
                json.dumps(raw_key, ensure_ascii=False) + ":" + _canonical(mapping[raw_key])
            )
        return "{" + ",".join(parts) + "}"
    raise TypeError(f"JCS cannot represent {type(value).__name__}")


def _sort_key(key: str) -> bytes:
    return key.encode("utf-16-be")


def jcs(value: object) -> bytes:
    """Canonical JSON bytes for `value` per RFC 8785 (the supported subset)."""
    return _canonical(value).encode("utf-8")
