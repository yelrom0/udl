"""45.31: text a person or an agent writes says `format: markdown` in its schema, so every page
that draws it knows to use `<Markdown>`; only the short list below stays plain, each with a
reason. Every operation's request and answer in the API's `openapi.json` is checked, so the whole
of udl is covered, not only the orchestrator's modules."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Final, TypeGuard

ROOT: Final = Path(__file__).resolve().parents[5]
OPENAPI: Final = ROOT / "web" / "packages" / "api" / "openapi.json"

# Field names that hold prose somebody wrote. A new field with one of these names must say it is
# markdown (or be listed in PLAIN with its reason).
WRITTEN: Final = frozenset(
    {
        "spec",
        "text",
        "answer",
        "outcome",
        "reasons",
        "reason",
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

# String formats that are identifiers or times, never prose to draw.
NON_TEXT_FORMATS: Final = frozenset(
    {"uuid", "date-time", "date", "duration", "path", "email", "uri", "url"}
)

# The few fields with a written-looking name that stay plain, and why.
PLAIN: dict[tuple[str, str], str] = {
    ("ListTasksRequest", "text"): "a search filter, not prose to draw",
    ("UnplacedLine", "text"): "a line of a plan file as the importer read it",
    ("Reference", "summary"): "a plain excerpt (first 200 characters) by its own contract",
    ("PreviewScheduleRequest", "spec"): "a schedule expression, not prose",
    ("RunInfo", "summary"): "a generated line about a run's outcome, shown as plain text",
    ("RunDetail", "summary"): "a generated line about a run's outcome, shown as plain text",
    ("ToolStarted", "summary"): "a tool's one-line runtime summary, never a secret",
    ("TurnEnded", "text"): "a transcript's one-line turn ending, shown as plain text",
    ("LoginReplyRequest", "text"): "what a person typed into a login prompt (a code or a line)",
    ("TextDelta", "text"): "a streamed model output fragment, not a field on a page",
    ("CommitInfo", "message"): "a git commit message, as git gave it",
    ("ErrorInfo", "message"): "an error's own words",
    ("MergeResult", "message"): "what GitHub said, as it said it",
    ("RunnerFailed", "message"): "a runner's error message, as it said it",
    ("RunnerLimited", "message"): "a runner's quota message, as it said it",
    ("FetchAttempt", "note"): "a fetch's own note about what it found",
    ("FetchedItemInfo", "note"): "a fetch's own note about an item",
    ("FetchedPageInfo", "note"): "a fetch's own note about a page",
}


def _is_object(value: object) -> TypeGuard[dict[str, object]]:
    return isinstance(value, dict)


def _is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def _object(value: object, what: str) -> dict[str, object]:
    assert _is_object(value), f"openapi.json: {what} is not an object"
    return value


def _schema_format(schema: dict[str, object]) -> str | None:
    """The text format a (possibly nullable) string schema says."""
    found = schema.get("format")
    if isinstance(found, str):
        return found
    for key in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(key)
        if not _is_list(branches):
            continue
        for branch in branches:
            if _is_object(branch):
                inside = _schema_format(branch)
                if inside is not None:
                    return inside
    return None


def _is_string(schema: dict[str, object]) -> bool:
    if schema.get("type") == "string":
        return True
    for key in ("anyOf", "oneOf", "allOf"):
        branches = schema.get(key)
        if _is_list(branches) and any(
            _is_object(branch) and _is_string(branch) for branch in branches
        ):
            return True
    return False


def _reachable() -> list[tuple[str, str, str | None]]:
    """Every (schema, field, format) reachable from an operation's request or answer."""
    document = _object(json.loads(OPENAPI.read_text()), "the document")
    components = _object(document.get("components"), "components")
    schemas = _object(components.get("schemas"), "schemas")
    paths = _object(document.get("paths"), "paths")
    found: list[tuple[str, str, str | None]] = []
    seen: set[str] = set()

    def walk(node: object, owner: str) -> None:
        if not _is_object(node):
            return
        ref = node.get("$ref")
        if isinstance(ref, str):
            name = ref.rsplit("/", 1)[-1]
            if name in seen:
                return
            seen.add(name)
            walk(_object(schemas.get(name), name), name)
            return
        for key in ("anyOf", "oneOf", "allOf"):
            branches = node.get(key)
            if _is_list(branches):
                for branch in branches:
                    walk(branch, owner)
        walk(node.get("items"), owner)
        properties = node.get("properties")
        if _is_object(properties):
            for field_name, field in properties.items():
                if not _is_object(field):
                    continue
                if field_name in WRITTEN and _is_string(field):
                    fmt = _schema_format(field)
                    if fmt not in NON_TEXT_FORMATS:
                        found.append((owner, field_name, fmt))
                walk(field, owner)

    for methods in paths.values():
        if not _is_object(methods):
            continue
        for operation in methods.values():
            if not _is_object(operation):
                continue
            body = operation.get("requestBody")
            if _is_object(body):
                content = body.get("content")
                if _is_object(content):
                    for media in content.values():
                        if _is_object(media):
                            walk(media.get("schema"), "")
            responses = operation.get("responses")
            if _is_object(responses):
                for response in responses.values():
                    if not _is_object(response):
                        continue
                    content = response.get("content")
                    if not _is_object(content):
                        continue
                    for media in content.values():
                        if _is_object(media):
                            walk(media.get("schema"), "")
    return found


def test_written_fields_are_markdown() -> None:
    found = _reachable()
    assert len(found) > 20, "the openapi walk found too few written fields to be checking"
    missing = sorted(
        f"{schema}.{field}"
        for schema, field, fmt in found
        if fmt != "markdown" and (schema, field) not in PLAIN
    )
    assert missing == [], (
        "fields holding written text must say format: markdown (or be listed in PLAIN with a "
        f"reason): {missing}"
    )


def test_every_plain_exception_is_real() -> None:
    fields = {(schema, field): fmt for schema, field, fmt in _reachable()}
    for key, reason in PLAIN.items():
        assert key in fields, f"{key} is not a written field any more; drop it from PLAIN"
        assert reason.strip() != ""
        assert fields[key] != "markdown", f"{key} is markdown now; drop it from PLAIN"
