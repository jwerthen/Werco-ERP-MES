"""Audit insert path keeps chain integrity after the skinny-tail / session-cache change."""

from app.models.audit_log import AuditLog
from app.services.audit_integrity_service import AuditIntegrityService
from app.services.audit_service import AuditService


def test_successive_rows_in_one_transaction_stay_chained(db_session, test_user):
    audit = AuditService(db_session, test_user)
    first = audit.log("CREATE", "part", 1, "P-1", new_values={"n": 1})
    second = audit.log("UPDATE", "part", 1, "P-1", old_values={"n": 1}, new_values={"n": 2})
    db_session.commit()

    assert first is not None and second is not None
    assert second.sequence_number == first.sequence_number + 1
    assert second.previous_hash == first.integrity_hash
    assert first.integrity_hash != second.integrity_hash


def test_required_audit_still_writes_and_verifies(db_session, test_user):
    audit = AuditService(db_session, test_user)
    entry = audit.log_required("UPDATE", "work_order", resource_id=7, resource_identifier="WO-7")
    db_session.commit()
    assert entry is not None
    stored = db_session.query(AuditLog).filter(AuditLog.id == entry.id).one()
    assert stored.integrity_hash
    assert stored.sequence_number >= 1
    report = AuditIntegrityService(db_session).verify_full_chain()
    assert report.chain_valid is True
    assert report.is_valid is True


def test_session_tail_is_cleared_after_commit(db_session, test_user):
    audit = AuditService(db_session, test_user)
    first = audit.log("CREATE", "part", 3, "P-3")
    db_session.commit()
    assert audit._session_chain_tail() is None
    second = audit.log("CREATE", "part", 4, "P-4")
    db_session.commit()
    assert second.sequence_number == first.sequence_number + 1
    assert second.previous_hash == first.integrity_hash


def test_skinny_tail_matches_orm_tail(db_session, test_user):
    audit = AuditService(db_session, test_user)
    audit.log("CREATE", "part", 2, "P-2")
    db_session.flush()
    audit._clear_session_chain_tail()
    nxt, prev = audit._read_skinny_tail()
    last = db_session.query(AuditLog).order_by(AuditLog.sequence_number.desc()).first()
    assert nxt == last.sequence_number + 1
    assert prev == last.integrity_hash
