"""63.12: the --shard hooks keep only a part's files and refuse what no part deals."""

# System Imports
import importlib.util
from pathlib import Path
from types import ModuleType

# Package Imports
import pytest

CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"


def _conftest() -> ModuleType:
    spec = importlib.util.spec_from_file_location("udl_tests_conftest", CONFTEST)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _Item:
    def __init__(self, path: Path) -> None:
        self.path = path

    def add_marker(self, marker: str) -> None:
        del marker


class _Hook:
    def __init__(self, calls: list[list[_Item]]) -> None:
        self.calls = calls

    def pytest_deselected(self, items: list[_Item]) -> None:
        self.calls.append(list(items))


class _Config:
    def __init__(self, shard: str | None) -> None:
        self.shard = shard
        self.hook = _Hook([])
        self.stash: dict[object, object] = {}

    def getoption(self, name: str, default: object = None) -> object:
        return self.shard if name == "shard" else default


def _items(paths: list[Path]) -> list[_Item]:
    return [_Item(path) for path in paths]


def test_ignore_collect_skips_a_file_of_another_part() -> None:
    hooks = _conftest()
    chosen, known, root = hooks._shard_files(_Config("1/4"))
    chosen_file = next(iter(chosen))
    other = next(name for name in sorted(known) if name not in chosen)
    assert hooks.pytest_ignore_collect(root / chosen_file, _Config("1/4")) is None
    assert hooks.pytest_ignore_collect(root / other, _Config("1/4")) is True
    assert hooks.pytest_ignore_collect(root / other, _Config(None)) is None


def test_ignore_collect_leaves_what_no_part_deals_to_collection(tmp_path: Path) -> None:
    hooks = _conftest()
    _, _, root = hooks._shard_files(_Config("1/4"))
    for path in (
        root / "tests/conftest.py",
        tmp_path / "test_outside.py",
        root / "tests/unit/test_nobody_deals_this.py",
    ):
        assert hooks.pytest_ignore_collect(path, _Config("1/4")) is None, path


def test_modifyitems_keeps_the_chosen_and_deselects_the_rest() -> None:
    hooks = _conftest()
    chosen, known, root = hooks._shard_files(_Config("1/4"))
    chosen_file = next(iter(chosen))
    other = next(name for name in sorted(known) if name not in chosen)
    items = _items([root / chosen_file, root / other])
    config = _Config("1/4")
    hooks.pytest_collection_modifyitems(config, items)
    assert [str(item.path.relative_to(root)) for item in items] == [chosen_file]
    assert len(config.hook.calls) == 1
    assert len(config.hook.calls[0]) == 1


def test_modifyitems_refuses_a_file_no_part_deals_and_one_outside(tmp_path: Path) -> None:
    hooks = _conftest()
    _, _, root = hooks._shard_files(_Config("1/4"))
    with pytest.raises(pytest.UsageError, match="not a test file the shard deals"):
        hooks.pytest_collection_modifyitems(
            _Config("1/4"), _items([root / "tests/unit/not_a_test.py"])
        )
    with pytest.raises(pytest.UsageError, match="not inside the repository"):
        hooks.pytest_collection_modifyitems(_Config("1/4"), _items([tmp_path / "test_x.py"]))


def test_a_bad_shard_is_refused_by_configure(monkeypatch: pytest.MonkeyPatch) -> None:
    hooks = _conftest()

    class _Run:
        @staticmethod
        def begin() -> object:
            return object()

        @staticmethod
        def joined() -> object:
            return object()

    monkeypatch.setattr(hooks, "Run", _Run)
    config = _Config("x")
    with pytest.raises(pytest.UsageError, match="shard"):
        hooks.pytest_configure(config)
