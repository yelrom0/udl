"""
----------------
- test_names.py -
----------------

People in the orchestrator are written `user:<handle>`: one module makes that name, says whether
a text is one, and gives its handle. The old `human:<name>` spelling is still read as the same
person, but new names are always written the new way.
"""

# Local Imports
from udl.plugins.apps.orch import names


def test_makes_a_persons_name() -> None:
    assert names.make("alice") == "user:alice"
    assert names.make("owner") == "user:owner"


def test_knows_a_persons_name_in_both_spellings() -> None:
    assert names.is_person("user:alice")
    assert names.is_person("human:alice")
    assert not names.is_person("deepseek-a")
    assert not names.is_person("")
    assert not names.is_person(None)


def test_gives_the_handle_of_a_persons_name_only() -> None:
    assert names.handle("user:alice") == "alice"
    assert names.handle("human:alice") == "alice"
    assert names.handle("deepseek-a") is None
    assert names.handle("") is None


def test_normalizes_old_input_to_the_new_spelling() -> None:
    assert names.normalize("human:alice") == "user:alice"
    assert names.normalize("user:alice") == "user:alice"
    assert names.normalize("deepseek-a") == "deepseek-a"


def test_gives_the_handle_of_an_old_spelling_only() -> None:
    assert names.legacy_handle("human:alice") == "alice"
    assert names.legacy_handle("user:alice") is None
    assert names.legacy_handle("deepseek-a") is None
