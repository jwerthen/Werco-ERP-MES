"""Enforce backend/pytest.ini's coverage floor on combined shard data.

Shard jobs measure coverage but cannot apply the suite-wide floor: each runner
sees only a slice of the tests. This script reads ``--cov-fail-under`` from
``backend/pytest.ini`` (the source of truth) and fails if the combined report
is below that number.
"""

from __future__ import annotations

import configparser
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
PYTEST_INI = REPO_ROOT / "backend" / "pytest.ini"


def coverage_floor() -> int:
    parser = configparser.RawConfigParser()
    parser.read(PYTEST_INI, encoding="utf-8")
    addopts = parser["pytest"]["addopts"]
    match = re.search(r"--cov-fail-under=(\d+)", addopts)
    if not match:
        raise SystemExit("backend/pytest.ini addopts no longer sets --cov-fail-under")
    return int(match.group(1))


def main() -> int:
    floor = coverage_floor()
    data_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(".coverage-shards")
    files = sorted(data_dir.glob("**/.coverage"))
    if not files:
        print(f"no .coverage files found under {data_dir}", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="werco-coverage-") as tmp:
        combine_dir = Path(tmp)
        for index, path in enumerate(files):
            shutil.copy2(path, combine_dir / f".coverage.{index}")
        combine = subprocess.run(
            [sys.executable, "-m", "coverage", "combine", str(combine_dir)],
            check=False,
        )
        if combine.returncode != 0:
            return combine.returncode

    report = subprocess.run(
        [sys.executable, "-m", "coverage", "report", f"--fail-under={floor}"],
        check=False,
    )
    return report.returncode


if __name__ == "__main__":
    raise SystemExit(main())
