"""CI guard: ``parts.revision`` has exactly one writer, and every caller of it names its door (unit change log PR 11).

Since PR 11 the revision writer (``part_revision_service.apply_part_revision_bump``) also sends the part's
open all-units engineering changes back for re-confirmation. A second writer of ``parts.revision`` would
move a part's revision WITHOUT that carry (and without the history row and the required audit), so this
AST scan of ``backend/app`` fails on:

1. any ``<x>.revision = ...`` / ``<x>.revision += ...`` outside ``part_revision_service.py``, except the
   allow-list below, keyed by ``(file, receiver name)`` with a reason each. A receiver name is not a type
   proof, so a new entry needs a reviewer's reason, never a pattern;
2. ``setattr(<x>, "revision", ...)`` with a literal key anywhere; any ``.values(...)`` / ``.update(...)``
   call that writes ``revision`` (a ``revision=`` keyword, or a dict -- literal or ``**`` -- keyed
   ``"revision"`` or ``Part.revision``: Core ``.values``, ``Query.update`` and the bulk ORM form);
   ``update(Part)`` / ``update(Part.__table__)`` reached as a bare name or an attribute (``sa.update``),
   and ``Part.__table__.update()``; and a SQL string (docstrings skipped) that is an
   ``UPDATE [public.]parts SET ... revision`` statement;
3. a ``setattr`` loop over a variable key in a function that names ``Part`` or one of the two schemas that
   write ``parts`` rows (``PartUpdate`` / ``MaterialUpdate``) without an ``assert_revision_unchanged(...)``
   call before the first such ``setattr``. Loops whose receiver is provably not a ``parts`` row are
   allow-listed by ``(file, function, receiver)`` with a reason. Today the guarded set is exactly
   ``parts.update_part`` and ``materials.update_material``, and it is pinned, so a new generic editor of
   ``parts`` rows shows up here;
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
PART_EDIT_SCHEMAS = {"Part", "PartUpdate", "MaterialUpdate"}
# (file, function, setattr receiver) -> why that variable-key setattr loop does not write a ``parts`` row,
# although the function names ``Part``. Kept honest the same way as the assignment allow-list.
ALLOWED_NON_PART_SETATTR: Dict[Tuple[str, str, str], str] = {
    ("api/endpoints/bom.py", "update_bom", "bom"): "a BOM header (boms row); Part is only locked for a rename",
    ("api/endpoints/bom.py", "update_bom_item", "item"): "a BOMItem (bom_items row); Part is only read for checks",
    ("api/endpoints/purchasing.py", "update_purchase_order", "po"): "a PurchaseOrder header row",
    ("api/endpoints/purchasing.py", "update_purchase_order", "line"): "a PurchaseOrderLine row",
    ("services/part_change_service.py", "edit_entry", "entry"): "a PartChangeEntry (part_change_entries row)",
}
SQL_PARTS_REVISION = re.compile(
    r"^\s*update\s+(\"?public\"?\.)?\"?parts\"?\s+set\b.*\brevision\b", re.IGNORECASE | re.DOTALL
)


def _modules() -> Iterator[Tuple[str, ast.Module]]:
    for path in sorted(APP.rglob("*.py")):
        yield path.relative_to(APP).as_posix(), ast.parse(path.read_text(), filename=str(path))


def _receiver(node: ast.expr) -> str:
    return ast.unparse(node)


def _docstring_nodes(tree: ast.Module) -> Set[int]:
    """``id()`` of every module / class / function docstring constant: prose, never SQL."""
    ids: Set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) and node.body:
            first = node.body[0]
            if isinstance(first, ast.Expr) and isinstance(first.value, ast.Constant):
                ids.add(id(first.value))
    return ids


def _is_part_ref(node: ast.expr) -> bool:
    """``Part`` or ``Part.__table__`` (any module prefix: ``models.Part`` too)."""
    if isinstance(node, ast.Attribute) and node.attr == "__table__":
        node = node.value
    return (isinstance(node, ast.Name) and node.id == "Part") or (
        isinstance(node, ast.Attribute) and node.attr == "Part"
    )


def _is_revision_key(node: object) -> bool:
    if isinstance(node, ast.Constant):
        return node.value == "revision"
    if isinstance(node, ast.Attribute):
        return node.attr == "revision" and _is_part_ref(node.value)
    return False


def _writes_revision(call: ast.Call) -> bool:
    """A ``.values(...)`` / ``.update(...)`` call whose keywords or dict arguments name ``revision``."""
    if any(keyword.arg == "revision" for keyword in call.keywords):
        return True
    dicts = [arg for arg in call.args if isinstance(arg, ast.Dict)]
    dicts += [kw.value for kw in call.keywords if kw.arg is None and isinstance(kw.value, ast.Dict)]
    for arg in list(call.args) + [kw.value for kw in call.keywords if kw.arg is None]:
        # ``dict(revision=...)`` passed positionally or splatted.
        if isinstance(arg, ast.Call) and isinstance(arg.func, ast.Name) and arg.func.id == "dict":
            if any(keyword.arg == "revision" for keyword in arg.keywords):
                return True
    return any(_is_revision_key(key) for d in dicts for key in d.keys)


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


def _bulk_writes(rel: str, tree: ast.Module) -> List[Tuple[str, int, str]]:
    found: List[Tuple[str, int, str]] = []
    docstrings = _docstring_nodes(tree)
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
            if isinstance(func, ast.Attribute) and func.attr in ("values", "update") and _writes_revision(node):
                found.append((rel, node.lineno, f".{func.attr}(... revision ...)"))
            func_name = func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""
            if func_name == "update" and node.args and _is_part_ref(node.args[0]):
                found.append((rel, node.lineno, "update(Part)"))
            if (
                isinstance(func, ast.Attribute)
                and func.attr == "update"
                and isinstance(func.value, ast.Attribute)
                and func.value.attr == "__table__"
                and _is_part_ref(func.value)
            ):
                found.append((rel, node.lineno, "Part.__table__.update()"))
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and id(node) not in docstrings
            and SQL_PARTS_REVISION.search(node.value)
        ):
            found.append((rel, node.lineno, "raw SQL UPDATE parts SET ... revision"))
    return found


def test_no_literal_setattr_bulk_update_or_raw_sql_writes_a_revision():
    found: List[Tuple[str, int, str]] = []
    for rel, tree in _modules():
        found += _bulk_writes(rel, tree)
    assert found == [], found


# Each of these would move a part's revision around the writer; the scan must flag every one.
_MUST_FLAG = [
    'setattr(part, "revision", "B")',
    'db.execute(update(Part).where(Part.id == 1).values(revision="B"))',
    'db.execute(sa.update(Part).where(Part.id == 1))',
    'db.execute(sqlalchemy.update(Part.__table__))',
    'db.execute(Part.__table__.update().where(Part.id == 1))',
    'stmt.values({"revision": "B"})',
    'stmt.values({Part.revision: "B"})',
    'stmt.values(**{"revision": "B"})',
    'tenant_query(db, Part, 1).filter(Part.id == 1).update({"revision": "B"})',
    'db.query(Part).update({Part.revision: "B"}, synchronize_session=False)',
    'q.update(dict(revision="B"))',
    'db.execute(text("UPDATE parts SET revision = :r WHERE id = :i"))',
    'db.execute(text("update public.parts set revision = :r"))',
    "db.execute(text('UPDATE \"parts\" SET \"revision\" = :r'))",
]
_MUST_NOT_FLAG = [
    'def f():\n    """The doors that update parts rows refuse a changed revision."""\n',
    'stmt.values(part_number="X")',
    'changes.update({"status": "x"})',
    'db.execute(update(BOMItem).values(quantity=1))',
]


def test_the_bulk_scan_catches_every_form_and_skips_prose():
    for snippet in _MUST_FLAG:
        assert _bulk_writes("x.py", ast.parse(snippet)), f"not flagged: {snippet}"
    for snippet in _MUST_NOT_FLAG:
        assert _bulk_writes("x.py", ast.parse(snippet)) == [], f"false positive: {snippet}"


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
    seen_allowed: Set[Tuple[str, str, str]] = set()
    for rel, tree in _modules():
        for fn in _functions(tree):
            names = {node.id for node in ast.walk(fn) if isinstance(node, ast.Name)}
            if not names & PART_EDIT_SCHEMAS:
                continue
            receivers = {
                ast.unparse(node.args[0])
                for node in ast.walk(fn)
                if isinstance(node, ast.Call) and _is_variable_setattr(node)
            }
            if not receivers:
                continue
            fn_name = getattr(fn, "name", "")
            allowed = {(rel, fn_name, r) for r in receivers} & set(ALLOWED_NON_PART_SETATTR)
            seen_allowed |= allowed
            if len(allowed) == len(receivers):
                continue
            first_setattr = _first_line(fn, _is_variable_setattr)
            editors.add((rel, fn_name))
            guard = _first_line(fn, _is_revision_guard)
            assert guard and guard < first_setattr, (
                f"{rel}:{fn_name} edits parts rows with setattr but does not call "
                "assert_revision_unchanged before it"
            )
    assert editors == GUARDED_PART_EDITORS
    assert seen_allowed == set(ALLOWED_NON_PART_SETATTR)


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
