"""45.31: text a person or an agent writes says `format: markdown` in its schema, so every page
that draws it knows to use `<Markdown>`; only the short list below stays plain, each with a
reason."""

from __future__ import annotations

import inspect
import json
import types
import typing
from typing import Any

from pydantic import BaseModel

from udl.plugins.apps.orch import agents, chat, models, records

# Field names that hold prose somebody wrote. A new field with one of these names must say it is
# markdown (or be listed in PLAIN with its reason).
WRITTEN = frozenset(
    {
        "spec",
        "text",
        "answer",
        "outcome",
        "reasons",
        "description",
        "rules",
        "body",
        "result",
        "note",
        "brief",
        "summary",
        "message",
        "quote",
        "draft",
    }
)

# The few fields with a written-looking name that stay plain, and why.
PLAIN: dict[tuple[str, str], str] = {
    ("ListTasksRequest", "text"): "a search filter, not prose to draw",
    ("UnplacedLine", "text"): "a line of a plan file as the importer read it",
    ("Reference", "summary"): "a plain excerpt (first 200 characters) by its own contract",
    ("Agents", "note"): "a CLI hint, excluded from the API answer",
}


def _is_text(annotation: Any) -> bool:
    if annotation is str:
        return True
    origin = typing.get_origin(annotation)
    if origin in (typing.Union, types.UnionType):
        return any(_is_text(arg) for arg in typing.get_args(annotation))
    return False


def _written_fields() -> list[tuple[str, str, str | None, Any]]:
    found: list[tuple[str, str, str | None, Any]] = []
    for module in (models, records, agents, chat):
        for name, cls in vars(module).items():
            if not (inspect.isclass(cls) and issubclass(cls, BaseModel)):
                continue
            if cls.__module__ != module.__name__:
                continue
            for field_name, field in cls.model_fields.items():
                if field_name not in WRITTEN or not _is_text(field.annotation):
                    continue
                extra = json.dumps(field.json_schema_extra, default=str)
                fmt = "markdown" if '"format": "markdown"' in extra else None
                found.append((name, field_name, fmt, cls))
    return found


def test_written_fields_are_markdown() -> None:
    missing = [
        f"{cls_name}.{field_name}"
        for cls_name, field_name, fmt, _ in _written_fields()
        if fmt != "markdown" and (cls_name, field_name) not in PLAIN
    ]
    assert missing == [], (
        "fields holding written text must be Markdown/MarkdownSpec/MarkdownText "
        f"(or listed in PLAIN with a reason): {missing}"
    )


def test_every_plain_exception_is_real() -> None:
    fields = {(cls_name, field_name): fmt for cls_name, field_name, fmt, _ in _written_fields()}
    for key, reason in PLAIN.items():
        assert key in fields, f"{key} is not a written field any more; drop it from PLAIN"
        assert reason.strip() != ""
        assert fields[key] != "markdown", f"{key} is markdown now; drop it from PLAIN"
