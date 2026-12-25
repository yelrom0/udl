"""
-------------------------
- test_shards.py -
-------------------------

63.12: test files are dealt out over parts, always the same way.
"""

# System Imports
from pathlib import Path

# Package Imports
import pytest

# Local Imports
from support import shards

ROOT = Path(__file__).resolve().parents[3]


def _files() -> list[str]:
    return sorted(str(path.relative_to(ROOT)) for path in (ROOT / "tests").rglob("test_*.py"))


def test_every_file_is_in_exactly_one_part() -> None:
    files = _files()
    weights = shards.load_weights()
    for total in (2, 3, 4):
        parts = [shards.for_part(files, weights, part, total) for part in range(1, total + 1)]
        chosen: set[str] = set()
        for part in parts:
            chosen.update(part)
        assert chosen == set(files)
        assert sum(len(part) for part in parts) == len(files)


def test_the_same_input_deals_the_same_way() -> None:
    files = _files()
    weights = shards.load_weights()
    first = [shards.for_part(files, weights, part, 4) for part in range(1, 5)]
    second = [shards.for_part(list(reversed(files)), weights, part, 4) for part in range(1, 5)]
    assert first == second


def test_a_new_file_is_dealt_too() -> None:
    files = [*_files(), "tests/unit/test_a_brand_new_file.py"]
    weights = shards.load_weights()
    parts = [shards.for_part(files, weights, part, 4) for part in range(1, 5)]
    chosen: set[str] = set()
    for part in parts:
        chosen.update(part)
    assert "tests/unit/test_a_brand_new_file.py" in chosen


@pytest.mark.parametrize("value", ["5/4", "0/4", "x", "1/0", "1", "1/2/3"])
def test_a_bad_part_is_refused(value: str) -> None:
    with pytest.raises(ValueError, match="shard"):
        shards.parse_shard(value)


def test_no_part_has_over_130_percent_of_the_average() -> None:
    files = _files()
    weights = shards.load_weights()
    average_weight = sum(weights.values()) / len(weights) if weights else 1.0
    for total in (2, 3, 4):
        loads: list[float] = []
        for part in range(1, total + 1):
            chosen = shards.for_part(files, weights, part, total)
            loads.append(sum(weights.get(name, average_weight) for name in chosen))
        average = sum(loads) / total
        assert max(loads) <= 1.3 * average, (total, loads, average)


def test_durations_are_summed_per_file(tmp_path: Path) -> None:
    text = (
        "0.50s call tests/unit/test_one.py::test_a\n"
        "0.25s call tests/unit/test_one.py::test_b\n"
        "1.00s setup tests/unit/test_two.py::test_c\n"
    )
    weights = shards.weights_from_durations(text)
    assert weights == {"tests/unit/test_one.py": 0.75, "tests/unit/test_two.py": 1.0}
