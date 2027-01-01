"""
------------------
- corrections.py -
------------------

What a correction says (45.45). Posts are never deleted, so an answer or a result that was a mistake
stays where it is, and a correction stands behind it that names it.
"""

__all__ = ["in_a_line", "with_why"]


def in_a_line(text: str, *, limit: int = 120) -> str:
    """`text` as a correction names it: its first line, cut at `limit` characters, and `…` when
    there was more (the whole of it stands right above the correction)."""
    whole = text.strip()
    line = whole.partition("\n")[0].strip()
    if len(line) > limit:
        line = line[:limit].rstrip()
    return line if line == whole else f"{line}…"


def with_why(text: str, why: str) -> str:
    """`text`, and behind it why the correction was made, when somebody said so."""
    said = why.strip()
    return f"{text} {said}" if said else text
