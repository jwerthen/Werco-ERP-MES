"""CI guard: ``parts.revision`` has exactly one writer, and every caller of it names its door (unit change log PR 11).

Since PR 11 the revision writer (``part_revision_service.apply_part_revision_bump``) also sends the part's
open all-units engineering changes back for re-confirmation. A second writer of ``parts.revision`` would
move a part's revision WITHOUT that carry (and without the history row and the required audit), so this
AST scan of ``backend/app`` fails on:

1. any ``<x>.revision = ...`` / ``<x>.revision += ...`` outside ``part_revision_service.py``, except the
   allow-list below, keyed by ``(file, receiver name)`` with a reason each. A receiver name is not a type
   proof, so a new entry needs a reviewer's reason, never a pattern;
2. ``setattr(<x>, "revision", ...)`` with a literal key anywhere; ``.values(revision=...)``; ``update(Part)``;
   and a SQL string that updates ``parts`` ... ``revision``;
3. a ``setattr`` loop over a variable key in a function that takes the two schemas that write ``parts``
   rows (``PartUpdate`` / ``MaterialUpdate``) without an ``assert_revision_unchanged(...)`` call before the
   first such ``setattr``. Today that is exactly ``parts.update_part`` and ``materials.update_material``,
   and the set is pinned, so a new generic editor of ``parts`` rows shows up here;
4. a call of ``apply_part_revision_bump`` that does not pass ``carry_source`` as a keyword with a string
   literal from the closed set.
"""

from __future__ import annotations

import ast
import re
from pathlib import Path
from typing import Dict, Iterator, List, Set, Tuple

from app.services.part_revision_service import CARRY_SOURCES

APP = Path(__file__).resolve().parents[1] / "app"
WRITER_FILE = "services/part_revision_service.py"

# (file relative to app/, receiver name) -> why that assignment is not a write of ``parts.revision``.
ALLOWED_REVISION_ASSIGNMENTS: Dict[Tuple[str, str], str] = {
    ("services/laser_nest_revision_service.py", "nest"): "a LaserNest (laser_nests.revision), a different table",
    ("services/part_change_import_service.py", "sheet"): "a ChangeLogImportSheet response object, not a row",
}
# The generic editors of ``parts`` rows, each guarded by ``assert_revision_unchanged`` before its setattr loop.
GUARDED_PART_EDITORS = {("api/endpoints/parts.py", "update_part"), ("api/endpoints/materials.py", "update_material")}
PART_EDIT_SCHEMAS = {"PartUpdate", "MaterialUpdate"}
SQL_PARTS_REVISION = re.compile(r"update\s+parts\b.*\brevision\b", re.IGNORECASE | re.DOTALL)


def _modules() -> Iterator[Tuple[str, ast.Module]]:
    for path in sorted(APP.rglob("*.py")):
        yield path.relative_to(APP).as_posix(), ast.parse(path.read_text(), filename=str(path))


def _receiver(node: ast.expr) -> str:
    return ast.unparse(node)


def _functions(tree: ast.Module) -> Iterator[ast.AST]:
    for node in ast.walk(tree):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            yield node


def test_no_other_code_assigns_a_revision_attribute():
    found: List[Tuple[str, str, int]] = []
    seen_allowed: Set[Tuple[str, str]] = set()
    for rel, tree in _modules():
        for node in ast.walk(tree):
            targets: List[ast.expr] = []
            if isinstance(node, ast.Assign):
                targets = list(node.targets)
            elif isinstance(node, (ast.AugAssign, ast.AnnAssign)):
                targets = [node.target]
            for target in targets:
                for sub in ast.walk(target):
                    # Store context only: ``write_cell(..., sheet.revision).font = x`` READS it.
                    if isinstance(sub, ast.Attribute) and sub.attr == "revision" and isinstance(sub.ctx, ast.Store):
                        if rel == WRITER_FILE:
                            continue
                        key = (rel, _receiver(sub.value))
                        if key in ALLOWED_REVISION_ASSIGNMENTS:
                            seen_allowed.add(key)
                            continue
                        found.append((rel, key[1], node.lineno))
    assert found == [], f"parts.revision is written only by apply_part_revision_bump; found {found}"
    # The allow-list stays honest: an entry nobody needs any more is deleted, not kept as a blanket pass.
    assert seen_allowed == set(ALLOWED_REVISION_ASSIGNMENTS)


def test_the_writer_assigns_part_revision_exactly_once():
    tree = dict(_modules())[WRITER_FILE]
    sites = [
        node.lineno
        for node in ast.walk(tree)
        if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Attribute) and t.attr == "revision" for t in node.targets)
    ]
    assert len(sites) == 1


def test_no_literal_setattr_bulk_update_or_raw_sql_writes_a_revision():
    found: List[Tuple[str, int, str]] = []
    for rel, tree in _modules():
        for node in ast.walk(tree):
            if isinstance(node, ast.Call):
                func = node.func
                if (
                    isinstance(func, ast.Name)
                    and func.id == "setattr"
                    and len(node.args) >= 2
                    and isinstance(node.args[1], ast.Constant)
                    and node.args[1].value == "revision"
                ):
                    found.append((rel, node.lineno, "setattr(..., 'revision', ...)"))
                if isinstance(func, ast.Attribute) and func.attr == "values":
                    if any(keyword.arg == "revision" for keyword in node.keywords):
                        found.append((rel, node.lineno, ".values(revision=...)"))
                if isinstance(func, ast.Name) and func.id == "update" and node.args:
                    if isinstance(node.args[0], ast.Name) and node.args[0].id == "Part":
                        found.append((rel, node.lineno, "update(Part)"))
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and SQL_PARTS_REVISION.search(node.value):
                found.append((rel, node.lineno, "raw SQL UPDATE parts ... revision"))
    assert found == [], found


def _first_line(fn: ast.AST, predicate) -> int:
    lines = [node.lineno for node in ast.walk(fn) if isinstance(node, ast.Call) and predicate(node)]
    return min(lines) if lines else 0


def _is_variable_setattr(node: ast.Call) -> bool:
    return (
        isinstance(node.func, ast.Name)
        and node.func.id == "setattr"
        and len(node.args) >= 2
        and not isinstance(node.args[1], ast.Constant)
    )


def _is_revision_guard(node: ast.Call) -> bool:
    func = node.func
    name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
    return name == "assert_revision_unchanged"


def test_every_generic_part_editor_refuses_a_changed_revision_before_its_setattr_loop():
    editors: Set[Tuple[str, str]] = set()
    for rel, tree in _modules():
        for fn in _functions(tree):
            names = {node.id for node in ast.walk(fn) if isinstance(node, ast.Name)}
            if not names & PART_EDIT_SCHEMAS:
                continue
            first_setattr = _first_line(fn, _is_variable_setattr)
            if not first_setattr:
                continue
            editors.add((rel, fn.name))
            guard = _first_line(fn, _is_revision_guard)
            assert guard and guard < first_setattr, (
                f"{rel}:{fn.name} edits parts rows with setattr but does not call "
                "assert_revision_unchanged before it"
            )
    assert editors == GUARDED_PART_EDITORS


def test_every_writer_call_names_its_door():
    calls: List[Tuple[str, int, object]] = []
    for rel, tree in _modules():
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            func = node.func
            name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if name != "apply_part_revision_bump":
                continue
            source = next((k.value for k in node.keywords if k.arg == "carry_source"), None)
            value = source.value if isinstance(source, ast.Constant) else None
            calls.append((rel, node.lineno, value))
    assert calls, "the writer has callers"
    bad = [call for call in calls if call[2] not in CARRY_SOURCES]
    assert bad == [], f"every apply_part_revision_bump call passes carry_source=<literal in {CARRY_SOURCES}>: {bad}"
    # Today's three doors, one each.
    assert sorted(call[2] for call in calls) == sorted(CARRY_SOURCES)
