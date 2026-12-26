"""
-------------------------
- shards.py -
-------------------------

63.12: deal whole test files out over equal-work parts.

Each part gets about the same sum of seconds from tests/shards.json. A file that is not in the
table counts with the average. The order is fixed (heaviest first, then by path), so every
runner deals the same way.
"""

# System Imports
import argparse
import json
import re
import sys
from collections.abc import Iterable, Mapping
from pathlib import Path

SHARDS_FILE = Path(__file__).resolve().parents[2] / "tests" / "shards.json"
_DURATION = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)s\s+\S+\s+(\S+)")


def parse_shard(value: str) -> tuple[int, int]:
    """Read `N/M`: part N of M (1-based); refuse anything else."""
    match = re.fullmatch(r"([0-9]+)/([0-9]+)", value.strip())
    if not match:
        raise ValueError(f"a shard is N/M, not {value!r}")
    part, total = int(match.group(1)), int(match.group(2))
    if total < 1 or part < 1 or part > total:
        raise ValueError(f"a shard is N/M with 1 <= N <= M, not {value!r}")
    return part, total


def load_weights(path: Path = SHARDS_FILE) -> dict[str, float]:
    if not path.exists():
        return {}
    loaded: dict[str, float] = json.loads(path.read_text())
    return {str(name): float(seconds) for name, seconds in loaded.items()}


def _weight(name: str, weights: Mapping[str, float], average: float) -> float:
    return weights.get(name, average)


def _average(weights: Mapping[str, float]) -> float:
    return sum(weights.values()) / len(weights) if weights else 1.0


def _ordered(files: Iterable[str], weights: Mapping[str, float]) -> list[tuple[str, float]]:
    average = _average(weights)
    unique = sorted(set(files))
    return sorted(
        ((name, _weight(name, weights, average)) for name in unique),
        key=lambda pair: (-pair[1], pair[0]),
    )


def deal(files: Iterable[str], weights: Mapping[str, float], total: int) -> list[list[str]]:
    """Whole files in `total` parts, heaviest first into the lightest part."""
    if total < 1:
        raise ValueError("the number of parts must be at least 1")
    parts: list[list[str]] = [[] for _ in range(total)]
    loads = [0.0] * total
    for name, weight in _ordered(files, weights):
        index = min(range(total), key=lambda i: (loads[i], i))
        parts[index].append(name)
        loads[index] += weight
    return parts


def for_part(files: Iterable[str], weights: Mapping[str, float], part: int, total: int) -> set[str]:
    """The files of part `part` (1-based) out of `total`."""
    if part < 1 or part > total:
        raise ValueError(f"part {part} is not in 1..{total}")
    return set(deal(files, weights, total)[part - 1])


def weights_from_durations(text: str) -> dict[str, float]:
    """Sum pytest `--durations=0` seconds per file."""
    totals: dict[str, float] = {}
    for line in text.splitlines():
        match = _DURATION.match(line)
        if not match:
            continue
        seconds, node = float(match.group(1)), match.group(2)
        name = node.split("::", 1)[0]
        totals[name] = totals.get(name, 0.0) + seconds
    return dict(sorted(totals.items()))


def write_weights(weights: Mapping[str, float], path: Path = SHARDS_FILE) -> None:
    path.write_text(json.dumps(dict(sorted(weights.items())), indent=2) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Deal test files out over parts (63.12).")
    parser.add_argument("--from", dest="durations", type=Path, help="pytest --durations=0 output")
    parser.add_argument("--out", type=Path, default=SHARDS_FILE)
    args = parser.parse_args(argv)
    if args.durations is None:
        parser.error("--from is required")
    weights = weights_from_durations(args.durations.read_text())
    write_weights(weights, args.out)
    sys.stdout.write(f"wrote {len(weights)} files to {args.out}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
