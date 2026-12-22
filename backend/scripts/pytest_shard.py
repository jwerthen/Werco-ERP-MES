"""Run one shard of the backend pytest suite.

CI's required ``Backend Tests`` check is an aggregator over several runners.
Each shard collects the full suite, keeps every Nth test id, and runs only that
slice. ``pytest.ini`` still supplies ``-n auto``, coverage measurement, and the
local floor. A slice cannot meet the suite-wide floor, so CI shards pass
``--cov-fail-under=0`` and the aggregator enforces ``pytest.ini``'s value on the
combined coverage data.

Usage (from ``backend/``)::

    python scripts/pytest_shard.py --shard 0 --shards 4 -- --cov-fail-under=0
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import tempfile
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def parse_collected_nodeids(output: str) -> list[str]:
    """Return pytest node ids from ``pytest --collect-only -q`` output."""
    nodeids = []
    for raw in output.splitlines():
        line = raw.strip()
        if "::" in line and not line.startswith("="):
            nodeids.append(line)
    return nodeids


def select_shard(nodeids: list[str], shard: int, shards: int) -> list[str]:
    """Keep every ``shards``-th node id, starting at ``shard`` (0-based)."""
    if shards < 1:
        raise ValueError("shards must be >= 1")
    if shard < 0 or shard >= shards:
        raise ValueError(f"shard must be in 0..{shards - 1}, got {shard}")
    return [nodeid for index, nodeid in enumerate(nodeids) if index % shards == shard]


def collect_nodeids() -> list[str]:
    # pytest.ini addopts includes --verbose, which beats a single -q and prints
    # the collect tree instead of node ids. -qq nets quiet output so every
    # collected test is one `path::nodeid` line the parser can read.
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "--collect-only",
            "-qq",
            "-n0",
            "--no-cov",
            "tests/",
        ],
        cwd=BACKEND_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        sys.stderr.write(result.stdout)
        sys.stderr.write(result.stderr)
        raise SystemExit(result.returncode)
    nodeids = parse_collected_nodeids(result.stdout)
    if not nodeids:
        sys.stderr.write(result.stdout)
        raise SystemExit("pytest collected no tests")
    return nodeids


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--shard", type=int, required=True, help="0-based shard index")
    parser.add_argument("--shards", type=int, required=True, help="total shard count")
    parser.add_argument(
        "pytest_args",
        nargs=argparse.REMAINDER,
        help="extra pytest args; a leading -- is ignored",
    )
    args = parser.parse_args(argv)
    extra = list(args.pytest_args)
    if extra and extra[0] == "--":
        extra = extra[1:]

    selected = select_shard(collect_nodeids(), args.shard, args.shards)
    if not selected:
        print(f"shard {args.shard}/{args.shards} selected no tests", file=sys.stderr)
        return 1

    print(f"shard {args.shard}/{args.shards}: running {len(selected)} tests")
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", suffix=".txt", delete=False) as handle:
        handle.write("\n".join(selected) + "\n")
        argfile = handle.name
    try:
        completed = subprocess.run(
            [sys.executable, "-m", "pytest", f"@{argfile}", *extra],
            cwd=BACKEND_ROOT,
            check=False,
        )
    finally:
        Path(argfile).unlink(missing_ok=True)
    return completed.returncode


if __name__ == "__main__":
    raise SystemExit(main())
