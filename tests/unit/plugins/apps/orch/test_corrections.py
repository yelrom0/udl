"""
-----------------------
- test_corrections.py -
-----------------------

What a correction says (45.45).
"""

# Package Imports
import pytest

# Local Imports
from udl.plugins.apps.orch.corrections import in_a_line, with_why


@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("Yes", "Yes"),
        ("  Yes \n", "Yes"),
        ("Yes\n\n- but later", "Yes…"),
        ("a" * 120, "a" * 120),
        ("a" * 121, f"{'a' * 120}…"),
        (f"{'a' * 119} b", f"{'a' * 119}…"),
        ("", ""),
    ],
)
def test_a_text_is_named_by_its_first_line(text: str, said: str) -> None:
    assert in_a_line(text) == said


def test_why_stands_behind_it_when_somebody_said_so() -> None:
    assert with_why("It was a mistake.", " Wrong repo. ") == "It was a mistake. Wrong repo."
    assert with_why("It was a mistake.", "  ") == "It was a mistake."
