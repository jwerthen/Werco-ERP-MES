"""Static guards for Labor AI's system-actor seam (spec 3.6-1 and 3.7).

1. Every site in ``backend/app`` that assigns ``.clock_out = `` is one of the six known
   writers, and each stamps ``clock_out_source`` within the next five lines -- so a new
   clock-out writer fails CI until it records its provenance.
2. No Labor AI module (``labor_ai_*`` / ``labor_*``) assigns a time entry's judgment fields;
   the only writer is ``labor_review_service`` (the one clock-out and the one approval writer).
3. No Labor AI module constructs the AI recommendation applier (owner ruling 3 stays intact
   for everything that is not labor).
"""

import re
from pathlib import Path

import pytest

pytestmark = [pytest.mark.unit]

APP = Path(__file__).resolve().parents[1] / "app"
EXPECTED_CLOCK_OUT_WRITERS = {
    "api/endpoints/shop_floor.py": 2,  # operator clock-out, completion auto-close
    "api/endpoints/work_orders.py": 1,  # office short close
    "services/shop_floor_commands.py": 2,  # hold auto-close, production auto-finish
    "services/process_sheet_service.py": 1,  # OOT -> NCR hold
    "services/labor_review_service.py": 1,  # THE set-clock-out writer (people and Labor AI)
}
_CLOCK_OUT_ASSIGN = re.compile(r"\.clock_out\s*=(?!=)")
_SOURCE_ASSIGN = re.compile(r"\.clock_out_source\s*=(?!=)")
_FORBIDDEN = re.compile(
    r"\.(clock_out|approved|approved_by|duration_hours|quantity_\w+|notes|entry_type|source)\s*=(?!=)"
)
WRITER = "labor_review_service.py"


def _py_files():
    return sorted(p for p in APP.rglob("*.py") if "__pycache__" not in p.parts)


def test_clock_out_writers_are_the_known_six_and_stamp_their_source():
    found = {}
    missing_stamp = []
    for path in _py_files():
        lines = path.read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if line.lstrip().startswith("#") or not _CLOCK_OUT_ASSIGN.search(line):
                continue
            rel = path.relative_to(APP).as_posix()
            found[rel] = found.get(rel, 0) + 1
            window = lines[index : index + 6]
            if not any(_SOURCE_ASSIGN.search(candidate) for candidate in window):
                missing_stamp.append(f"{rel}:{index + 1}")
    assert found == EXPECTED_CLOCK_OUT_WRITERS
    assert missing_stamp == [], f"clock-out writers without a clock_out_source stamp: {missing_stamp}"


def test_no_labor_module_writes_judgment_fields_except_the_writer():
    offenders = []
    modules = [p for p in (APP / "services").glob("labor_*.py")] + [p for p in APP.rglob("labor_ai*.py")]
    assert any(p.name == "labor_ai_sweep_service.py" for p in modules)
    for path in sorted(set(modules)):
        if path.name == WRITER:
            continue
        for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
            if line.lstrip().startswith("#"):
                continue
            if _FORBIDDEN.search(line):
                offenders.append(f"{path.relative_to(APP).as_posix()}:{number}: {line.strip()}")
    assert offenders == []


def test_no_labor_module_constructs_the_ai_action_applier():
    needle = "AIActionApplier" + "("
    offenders = [
        p.relative_to(APP).as_posix()
        for p in sorted(set(APP.rglob("labor_*.py")))
        if needle in p.read_text(encoding="utf-8")
    ]
    assert offenders == []
