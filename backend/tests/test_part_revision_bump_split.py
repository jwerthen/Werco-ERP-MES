"""PR 4c: the part-revision bump verb split into a writer and its audit, with the wrapper unchanged.

* :func:`apply_part_revision_bump` validates and writes (baseline on the first bump, the bump row,
  ``parts.revision``), flushes, and NEVER audits -- so a composite verb can flush every row before it
  takes the global audit-chain lock.
* :func:`log_part_revision_bump` writes the one required audit row, merging a caller's ``extra_data``
  without letting it drop the standard keys.
* :func:`bump_part_revision` is exactly the two in sequence: same history rows, same audit content
  (``old_values`` keeps the stored label, blank -> ``None``). Since PR 11 it returns the whole
  ``RevisionBump`` and every caller names its door (``carry_source``).

The PR 1 route tests (``tests/api/test_part_revisions.py``) are the byte-level regression for the
wrapper; these pin the halves directly. Every name and value is synthetic (ZZ-###-TEST-A).
"""

from __future__ import annotations

from typing import List

import pytest
from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.part import Part
from app.models.part_revision import PartRevision
from app.models.user import UserRole
from app.services.audit_service import AuditService
from app.services.part_revision_service import (
    BASELINE_REASON,
    apply_part_revision_bump,
    bump_part_revision,
    log_part_revision_bump,
)
from tests.api.kiosk_test_helpers import make_user

pytestmark = [pytest.mark.integration, pytest.mark.requires_db]

_counter = iter(range(1, 10_000))


def _part(db: Session, revision: str = "A") -> Part:
    n = next(_counter)
    part = Part(
        part_number=f"ZZ-{n:03d}-SPLIT-A",
        name=f"Split test part {n}",
        part_type="manufactured",
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        company_id=1,
    )
    db.add(part)
    db.commit()
    return part


def _history(db: Session, part: Part) -> List[tuple]:
    rows = db.query(PartRevision).filter(PartRevision.part_id == part.id).order_by(PartRevision.id).all()
    return [(row.revision, row.previous_revision, row.reason) for row in rows]


def _audit_rows(db: Session, part: Part) -> List[AuditLog]:
    return (
        db.query(AuditLog)
        .filter(AuditLog.resource_type == "part", AuditLog.resource_id == part.id)
        .order_by(AuditLog.id)
        .all()
    )


@pytest.fixture
def actor(db_session: Session):
    user = make_user(db_session, role=UserRole.ADMIN)
    db_session.commit()
    return user


def test_apply_writes_and_flushes_every_row_and_never_audits(db_session, actor, monkeypatch):
    part = _part(db_session)
    called: List[str] = []
    monkeypatch.setattr(AuditService, "log_required", lambda self, *a, **k: called.append("log_required"))
    monkeypatch.setattr(AuditService, "log", lambda self, *a, **k: called.append("log"))

    bump = apply_part_revision_bump(
        db_session, part, " b ", " DXF trimmed ", actor, company_id=1, carry_source="revision_door"
    )

    assert called == []
    assert list(db_session.new) == []  # flushed
    assert part.revision == "B"
    assert _history(db_session, part) == [("A", None, BASELINE_REASON), ("B", "A", "DXF trimmed")]
    assert (bump.stored, bump.previous, bump.label, bump.reason, bump.baseline_seeded) == (
        "A",
        "A",
        "B",
        "DXF trimmed",
        True,
    )
    assert bump.row.id is not None and bump.row.revision == "B"
    assert bump.carried == ()  # nothing to carry (PR 11)


def test_apply_requires_a_known_carry_source(db_session, actor):
    part = _part(db_session)
    with pytest.raises(ValueError):
        apply_part_revision_bump(db_session, part, "B", "x", actor, company_id=1, carry_source="somewhere_else")
    with pytest.raises(TypeError):
        apply_part_revision_bump(db_session, part, "B", "x", actor, company_id=1)  # type: ignore[call-arg]
    assert part.revision == "A" and _history(db_session, part) == []


def test_log_names_an_empty_carry_on_the_bump_row(db_session, actor):
    part = _part(db_session)
    bump = apply_part_revision_bump(db_session, part, "B", "x", actor, company_id=1, carry_source="revision_door")
    log_part_revision_bump(AuditService(db_session, user=actor, company_id=1), part, bump, company_id=1)
    db_session.commit()
    (row,) = _audit_rows(db_session, part)
    assert row.extra_data["carried_forward_entry_ids"] == []


def test_apply_seeds_the_baseline_only_once(db_session, actor):
    part = _part(db_session)
    apply_part_revision_bump(db_session, part, "B", "first", actor, company_id=1, carry_source="revision_door")
    second = apply_part_revision_bump(
        db_session, part, "C", "second", actor, company_id=1, carry_source="revision_door"
    )
    assert second.baseline_seeded is False
    assert [label for label, *_ in _history(db_session, part)] == ["A", "B", "C"]


@pytest.mark.parametrize(
    "label, reason, status",
    [("REV 1", "ok", 422), ("B", "   ", 422), ("a", "same as current", 409)],
    ids=["bad-label", "blank-reason", "current-label"],
)
def test_apply_refuses_before_any_write(db_session, actor, label, reason, status):
    part = _part(db_session)
    with pytest.raises(HTTPException) as caught:
        apply_part_revision_bump(db_session, part, label, reason, actor, company_id=1, carry_source="revision_door")
    assert caught.value.status_code == status
    db_session.rollback()
    db_session.expire_all()
    assert db_session.get(Part, part.id).revision == "A"
    assert _history(db_session, part) == []


def test_apply_refuses_a_reused_label_409(db_session, actor):
    part = _part(db_session)
    apply_part_revision_bump(db_session, part, "B", "first", actor, company_id=1, carry_source="revision_door")
    with pytest.raises(HTTPException) as caught:
        apply_part_revision_bump(db_session, part, "a", "back again", actor, company_id=1, carry_source="revision_door")
    assert caught.value.status_code == 409


def test_log_writes_one_required_row_and_merges_extra_data(db_session, actor):
    part = _part(db_session)
    bump = apply_part_revision_bump(
        db_session, part, "B", "DXF trimmed", actor, company_id=1, carry_source="revision_door"
    )
    audit = AuditService(db_session, user=actor, company_id=1)
    log_part_revision_bump(audit, part, bump, company_id=1, extra_data={"part_change_entry_id": 7, "unit_part_id": 3})
    db_session.commit()

    rows = _audit_rows(db_session, part)
    assert len(rows) == 1
    row = rows[0]
    assert (row.old_values, row.new_values) == ({"revision": "A"}, {"revision": "B"})
    assert row.extra_data["event"] == "part_revision_bump"
    assert row.extra_data["part_revision_id"] == bump.row.id
    assert row.extra_data["baseline_seeded"] is True
    assert (row.extra_data["part_change_entry_id"], row.extra_data["unit_part_id"]) == (7, 3)
    assert "from A to B: DXF trimmed" in row.description


def test_log_old_values_is_none_for_a_blank_stored_revision(db_session, actor):
    part = _part(db_session, revision="")
    bump = apply_part_revision_bump(
        db_session, part, "B", "first real label", actor, company_id=1, carry_source="revision_door"
    )
    assert (bump.stored, bump.previous) == ("", "A")
    log_part_revision_bump(AuditService(db_session, user=actor, company_id=1), part, bump, company_id=1)
    db_session.commit()
    assert _audit_rows(db_session, part)[0].old_values == {"revision": None}


def test_the_wrapper_equals_apply_then_log(db_session, actor):
    wrapped = _part(db_session)
    split = _part(db_session)
    audit = AuditService(db_session, user=actor, company_id=1)

    returned = bump_part_revision(db_session, wrapped, "B", "DXF trimmed", actor, company_id=1, audit=audit)
    bump = apply_part_revision_bump(
        db_session, split, "B", "DXF trimmed", actor, company_id=1, carry_source="revision_door"
    )
    log_part_revision_bump(audit, split, bump, company_id=1)
    db_session.commit()

    assert isinstance(returned.row, PartRevision) and returned.row.revision == "B"
    assert _history(db_session, wrapped) == _history(db_session, split)

    def comparable(row: AuditLog) -> dict:
        extra = {k: v for k, v in row.extra_data.items() if k != "part_revision_id"}
        return {
            "action": row.action,
            "old": row.old_values,
            "new": row.new_values,
            "extra": extra,
            "description": row.description.replace(wrapped.part_number, "<pn>").replace(split.part_number, "<pn>"),
        }

    (wrapped_row,) = _audit_rows(db_session, wrapped)
    (split_row,) = _audit_rows(db_session, split)
    assert comparable(wrapped_row) == comparable(split_row)
    assert "part_change_entry_id" not in wrapped_row.extra_data  # the plain door names no composite record
