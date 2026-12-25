"""RFC 8785 canonical JSON examples that fit the supported types."""

import pytest

from udl.audit.jcs import jcs


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "null"),
        (True, "true"),
        (False, "false"),
        (0, "0"),
        (42, "42"),
        (-1, "-1"),
        ("", '""'),
        ("hello", '"hello"'),
        ('a"b\\c', '"a\\"b\\\\c"'),
        ("\u20ac", '"\u20ac"'),
        ([], "[]"),
        ([1, "a", True, None], '[1,"a",true,null]'),
        ({}, "{}"),
        ({"b": 1, "a": 2}, '{"a":2,"b":1}'),
        ({"a": {"y": 1, "x": 2}}, '{"a":{"x":2,"y":1}}'),
        ({"\u20ac": 1, "a": 2}, '{"a":2,"\u20ac":1}'),
    ],
)
def test_jcs_canonical_examples(value: object, expected: str) -> None:
    assert jcs(value) == expected.encode()


@pytest.mark.parametrize("value", [1.5, float("nan"), float("inf"), b"bytes", {1: "x"}, object()])
def test_jcs_refuses_values_outside_its_types(value: object) -> None:
    with pytest.raises(TypeError):
        jcs(value)
