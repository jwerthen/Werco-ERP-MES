"""PR 12a: one BOM label rule at every door, and the rename under the part lock.

* ``normalize_bom_label`` -- strip every end whitespace, upper-case, 422 blank / over 20;
* the first-BOM doors (``POST /bom/``, ``POST /bom/import``, the legacy ``POST /bom/import/commit``)
  store the normalized label; the importers' new assembly PART keeps its revision as before;
* the rename (``PUT /bom/{id}``): ``null`` and the stored label (up to case / end spaces) are
  ignored, a real rename locks the part and then the BOM, 404s on a deleted part, probes with the
  shared 409 text, and an ``IntegrityError`` past the probe is that same 409 with nothing saved;
* ``release_bom`` reads the BOM row ``FOR UPDATE``; the Unit Setup reconcile locks the assembly
  part before the BOM.

SQLite ignores ``FOR UPDATE``, so the locks are proven by the ``SELECT ... FOR UPDATE`` the ORM
issues, in order -- not by blocking. Fictitious data only: ZZ-100-TEST-A, ZZ-200-TEST-B.
"""

import io
from types import SimpleNamespace
from typing import List

import pytest
from fastapi import HTTPException
from sqlalchemy import event
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as OrmSession

from app.api.endpoints.bom import _is_active_bom_clash, _is_bom_label_clash
from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.services import bom_revision_service
from app.services.bom_import_service import _existing_bom_for_reconcile
from app.services.bom_revision_service import (
    BOM_LABEL_BLANK_DETAIL,
    BOM_LABEL_MAX_LENGTH,
    BOM_LABEL_TOO_LONG_DETAIL,
    normalize_bom_label,
)

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

API = "/api/v1/bom"
ASSEMBLY = "ZZ-100-TEST-A"


def _part(db: OrmSession, number: str, part_type: str = "assembly", *, revision: str = "A") -> Part:
    part = Part(
        part_number=number,
        name=f"{number} name",
        part_type=part_type,
        unit_of_measure="each",
        revision=revision,
        is_active=True,
        company_id=1,
    )
    db.add(part)
    db.flush()
    return part


def _bom(db: OrmSession, part: Part, revision, *, status: str = "draft", is_active: bool = False) -> BOM:
    bom = BOM(part_id=part.id, revision=revision, status=status, is_active=is_active, company_id=1)
    db.add(bom)
    db.flush()
    return bom


def _line(db: OrmSession, bom: BOM, component: Part) -> None:
    db.add(
        BOMItem(
            bom_id=bom.id,
            component_part_id=component.id,
            item_number=10,
            find_number="1",
            quantity=1.0,
            item_type="buy",
            line_type="component",
            company_id=1,
        )
    )
    db.flush()


@pytest.fixture
def world(db_session: OrmSession):
    """ZZ-100-TEST-A with an active released rev A and a draft rev B; component ZZ-200-TEST-B."""
    db = db_session
    assembly = _part(db, ASSEMBLY)
    component = _part(db, "ZZ-200-TEST-B", "purchased")
    released = _bom(db, assembly, "A", status="released", is_active=True)
    _line(db, released, component)
    draft = _bom(db, assembly, "B")
    _line(db, draft, component)
    db.commit()
    return {"assembly": assembly, "component": component, "released": released, "draft": draft}


@pytest.fixture
def locked():
    """The entity of every ``SELECT ... FOR UPDATE`` the session issues, in order."""
    seen: List[str] = []

    def record(state):
        if not state.is_select or state.statement._for_update_arg is None:
            return
        descriptions = getattr(state.statement, "column_descriptions", None) or []
        entity = descriptions[0].get("entity") if descriptions else None
        seen.append(getattr(entity, "__name__", str(entity)))

    event.listen(OrmSession, "do_orm_execute", record)
    yield seen
    event.remove(OrmSession, "do_orm_execute", record)


def _bom_updates(db: OrmSession) -> List[AuditLog]:
    return db.query(AuditLog).filter(AuditLog.resource_type == "bom", AuditLog.action == "UPDATE").all()


def _labels(db: OrmSession, part: Part) -> List:
    db.expire_all()
    return sorted((b.id, b.revision) for b in db.query(BOM).filter(BOM.part_id == part.id).all())


def _taken(label: str) -> str:
    return f"Part {ASSEMBLY} already has a BOM at revision {label} (a deleted one counts: restore it)."


# --------------------------------------------------------------------------- the helper


class TestNormalizeBomLabel:
    @pytest.mark.parametrize(
        "raw, expected",
        [(" b ", "B"), ("b\t", "B"), ("\nc\r", "C"), ("rev a", "REV A"), ("N/A", "N/A"), ("x" * 20, "X" * 20)],
    )
    def test_stripped_and_upper_cased_with_no_pattern(self, raw, expected):
        assert normalize_bom_label(raw) == expected

    @pytest.mark.parametrize("raw", ["", "   ", "\t\n"])
    def test_blank_is_422(self, raw):
        with pytest.raises(HTTPException) as refused:
            normalize_bom_label(raw)
        assert (refused.value.status_code, refused.value.detail) == (422, BOM_LABEL_BLANK_DETAIL)

    def test_over_the_column_width_is_422(self):
        with pytest.raises(HTTPException) as refused:
            normalize_bom_label("x" * 21)
        assert (refused.value.status_code, refused.value.detail) == (422, BOM_LABEL_TOO_LONG_DETAIL)

    def test_the_limit_is_the_column_width(self):
        assert BOM_LABEL_MAX_LENGTH == BOM.__table__.c.revision.type.length

    def test_end_spaces_do_not_count_toward_the_limit(self):
        assert normalize_bom_label("  " + "y" * 20 + "  ") == "Y" * 20


class TestLabelClashMatcher:
    class _Diag:
        def __init__(self, name):
            self.constraint_name = name

    class _PgError(Exception):
        def __init__(self, name):
            super().__init__(name)
            self.diag = TestLabelClashMatcher._Diag(name)

    @staticmethod
    def _err(orig):
        return IntegrityError("UPDATE boms", {}, orig)

    def test_both_label_keys_are_clashes_on_postgres(self):
        assert _is_bom_label_clash(self._err(self._PgError("uq_boms_company_part_revision")))
        assert _is_bom_label_clash(self._err(self._PgError("uq_boms_company_part_revision_norm")))

    def test_both_label_keys_are_clashes_on_sqlite(self):
        raw = "UNIQUE constraint failed: boms.company_id, boms.part_id, boms.revision"
        norm = "UNIQUE constraint failed: index 'uq_boms_company_part_revision_norm'"
        assert _is_bom_label_clash(self._err(Exception(raw)))
        assert _is_bom_label_clash(self._err(Exception(norm)))
        # The active-BOM matcher stays blind to both (its SQLite match is exact).
        assert not _is_active_bom_clash(self._err(Exception(raw)))
        assert not _is_active_bom_clash(self._err(Exception(norm)))

    def test_other_keys_are_not_label_clashes(self):
        assert not _is_bom_label_clash(self._err(self._PgError("uq_boms_company_part_active")))
        assert not _is_bom_label_clash(self._err(self._PgError("uq_audit_log_sequence_number")))
        assert not _is_bom_label_clash(self._err(Exception("UNIQUE constraint failed: boms.company_id, boms.part_id")))
        assert not _is_bom_label_clash(self._err(Exception("UNIQUE constraint failed: audit_log.sequence_number")))


# --------------------------------------------------------------------------- first-BOM doors


class TestFirstBomDoorsStoreNormalizedLabels:
    def test_create_bom_stores_the_normalized_label(self, client, db_session, admin_headers):
        part = _part(db_session, ASSEMBLY)
        db_session.commit()
        response = client.post(f"{API}/", headers=admin_headers, json={"part_id": part.id, "revision": " b\t"})
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == "B"
        assert _labels(db_session, part) == [(response.json()["id"], "B")]

    @pytest.mark.parametrize("raw, detail", [("   ", BOM_LABEL_BLANK_DETAIL), ("x" * 21, BOM_LABEL_TOO_LONG_DETAIL)])
    def test_create_bom_refuses_a_bad_label_422_writing_nothing(self, client, db_session, admin_headers, raw, detail):
        part = _part(db_session, ASSEMBLY)
        db_session.commit()
        response = client.post(f"{API}/", headers=admin_headers, json={"part_id": part.id, "revision": raw})
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == detail
        assert _labels(db_session, part) == []

    def test_legacy_import_commit_stores_the_bom_label_normalized_and_the_part_revision_as_before(
        self, client, db_session, admin_headers
    ):
        response = client.post(
            f"{API}/import/commit",
            headers=admin_headers,
            json={
                "document_type": "bom",
                "assembly": {"part_number": ASSEMBLY, "name": "ZZ assembly", "revision": " b "},
                "items": [
                    {
                        "line_number": 10,
                        "part_number": "ZZ-200-TEST-B",
                        "description": "ZZ bracket",
                        "quantity": 1,
                        "item_type": "buy",
                        "line_type": "component",
                    }
                ],
                "create_missing_parts": True,
            },
        )
        assert response.status_code == 201, response.text
        db_session.expire_all()
        assert db_session.get(BOM, response.json()["bom_id"]).revision == "B"
        assert db_session.query(Part).filter(Part.part_number == ASSEMBLY).one().revision == "b"

    def test_legacy_import_commit_refuses_a_long_label_before_any_write(self, client, db_session, admin_headers):
        response = client.post(
            f"{API}/import/commit",
            headers=admin_headers,
            json={
                "document_type": "bom",
                "assembly": {"part_number": ASSEMBLY, "name": "ZZ assembly", "revision": "x" * 21},
                "items": [
                    {
                        "line_number": 10,
                        "part_number": "ZZ-200-TEST-B",
                        "description": "ZZ bracket",
                        "quantity": 1,
                        "item_type": "buy",
                        "line_type": "component",
                    }
                ],
                "create_missing_parts": True,
            },
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == BOM_LABEL_TOO_LONG_DETAIL
        db_session.expire_all()
        assert db_session.query(Part).count() == 0
        assert db_session.query(BOM).count() == 0

    def test_one_shot_import_stores_the_bom_label_normalized(self, client, db_session, admin_headers, monkeypatch):
        monkeypatch.setattr("app.api.endpoints.bom.save_uploaded_document", lambda content, filename: "/tmp/zz.pdf")
        monkeypatch.setattr(
            "app.api.endpoints.bom.extract_text_from_document",
            lambda path: SimpleNamespace(text="ZZ BOM document text " * 10, is_ocr=False),
        )
        monkeypatch.setattr(
            "app.api.endpoints.bom.extract_bom_data_with_llm",
            lambda text, is_ocr=False, company_id=None: {
                "document_type": "bom",
                "assembly": {"part_number": ASSEMBLY, "name": "ZZ assembly", "revision": " c "},
                "items": [
                    {
                        "line_number": 10,
                        "part_number": "ZZ-200-TEST-B",
                        "description": "ZZ bracket",
                        "quantity": 1,
                        "item_type": "buy",
                        "line_type": "component",
                    }
                ],
                "extraction_confidence": "high",
            },
        )
        response = client.post(
            f"{API}/import",
            headers=admin_headers,
            files={"file": ("zz.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
        )
        assert response.status_code == 201, response.text
        db_session.expire_all()
        assert db_session.get(BOM, response.json()["bom_id"]).revision == "C"
        assert db_session.query(Part).filter(Part.part_number == ASSEMBLY).one().revision == "c"

    def test_one_shot_import_refuses_a_long_label_422_before_any_write(
        self, client, db_session, admin_headers, monkeypatch
    ):
        monkeypatch.setattr("app.api.endpoints.bom.save_uploaded_document", lambda content, filename: "/tmp/zz.pdf")
        monkeypatch.setattr(
            "app.api.endpoints.bom.extract_text_from_document",
            lambda path: SimpleNamespace(text="ZZ BOM document text " * 10, is_ocr=False),
        )
        monkeypatch.setattr(
            "app.api.endpoints.bom.extract_bom_data_with_llm",
            lambda text, is_ocr=False, company_id=None: {
                "document_type": "bom",
                "assembly": {"part_number": ASSEMBLY, "name": "ZZ assembly", "revision": "x" * 21},
                "items": [
                    {
                        "line_number": 10,
                        "part_number": "ZZ-200-TEST-B",
                        "description": "ZZ bracket",
                        "quantity": 1,
                        "item_type": "buy",
                        "line_type": "component",
                    }
                ],
                "extraction_confidence": "high",
            },
        )
        response = client.post(
            f"{API}/import",
            headers=admin_headers,
            files={"file": ("zz.pdf", io.BytesIO(b"%PDF-1.4 fake"), "application/pdf")},
        )
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == BOM_LABEL_TOO_LONG_DETAIL
        db_session.expire_all()
        assert db_session.query(Part).count() == 0
        assert db_session.query(BOM).count() == 0


# --------------------------------------------------------------------------- the database backstop


class TestNormalizedIndexOnTheTestSchema:
    """The ``create_all`` schema every API test runs on carries migration 147's index.

    It is what refuses a door that skips the helper (a raw ORM write here stands in for one).
    """

    @pytest.mark.parametrize("twin, deleted", [(" b", False), ("b ", False), ("B", True), (" B ", True)])
    def test_a_normalized_twin_is_refused_live_or_deleted(self, db_session, twin, deleted):
        part = _part(db_session, ASSEMBLY)
        first = _bom(db_session, part, "B")
        first.is_deleted = deleted
        db_session.commit()
        db_session.add(BOM(part_id=part.id, revision=twin, status="draft", is_active=False, company_id=1))
        with pytest.raises(IntegrityError) as refused:
            db_session.flush()
        assert _is_bom_label_clash(refused.value)
        db_session.rollback()

    def test_null_labels_and_other_parts_are_not_twins(self, db_session):
        part = _part(db_session, ASSEMBLY)
        other = _part(db_session, "ZZ-300-TEST-C")
        # The column default turns a constructor ``None`` into "A", so the NULLs are written after.
        for placeholder in ("N1", "N2"):
            _bom(db_session, part, placeholder).revision = None
            db_session.flush()
        _bom(db_session, part, "B")
        _bom(db_session, other, " b")
        db_session.commit()
        assert sorted(label or "" for _, label in _labels(db_session, part)) == ["", "", "B"]


# --------------------------------------------------------------------------- the rename


class TestRename:
    def test_a_rename_is_stored_normalized_and_audited(self, client, db_session, admin_headers, world):
        draft = world["draft"]
        response = client.put(f"{API}/{draft.id}", headers=admin_headers, json={"revision": " c\t"})
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == "C"
        rows = _bom_updates(db_session)
        assert len(rows) == 1
        assert rows[0].old_values == {"revision": "B"} and rows[0].new_values == {"revision": "C"}

    @pytest.mark.parametrize("sent", ["a", " A ", "a\t"])
    def test_a_label_another_bom_has_is_409_with_the_shared_text(self, client, db_session, admin_headers, world, sent):
        before = _labels(db_session, world["assembly"])
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": sent})
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == _taken("A")
        assert _labels(db_session, world["assembly"]) == before
        assert _bom_updates(db_session) == []

    def test_a_deleted_bom_holds_its_label(self, client, db_session, admin_headers, world):
        tomb = _bom(db_session, world["assembly"], "D")
        tomb.is_deleted = True
        db_session.commit()
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": " d"})
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == _taken("D")

    @pytest.mark.parametrize("sent", ["b", " B ", "B"])
    def test_the_stored_label_up_to_case_and_spaces_is_ignored(self, client, db_session, admin_headers, world, sent):
        before = _labels(db_session, world["assembly"])
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": sent})
        assert response.status_code == 200, response.text
        assert _labels(db_session, world["assembly"]) == before
        assert _bom_updates(db_session) == []

    @pytest.mark.parametrize("sent", ["b", " b ", "B"])
    def test_a_legacy_lower_case_draft_label_re_saved_is_left_as_stored(
        self, client, db_session, admin_headers, world, locked, sent
    ):
        legacy = _bom(db_session, world["assembly"], "g")
        db_session.commit()
        sent = sent.replace("b", "g").replace("B", "G")
        response = client.put(f"{API}/{legacy.id}", headers=admin_headers, json={"revision": sent})
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == "g"
        db_session.expire_all()
        assert db_session.get(BOM, legacy.id).revision == "g"  # no existing label is rewritten (owner Q2)
        assert _bom_updates(db_session) == []
        assert locked == []  # not a rename: no part lock

    def test_a_form_echo_of_a_legacy_label_on_a_released_bom_edits_the_description_only(
        self, client, db_session, admin_headers, world
    ):
        legacy = _bom(db_session, world["assembly"], "e", status="released")
        db_session.commit()
        response = client.put(
            f"{API}/{legacy.id}", headers=admin_headers, json={"revision": "E", "description": "ZZ new text"}
        )
        assert response.status_code == 200, response.text
        db_session.expire_all()
        row = db_session.get(BOM, legacy.id)
        assert (row.revision, row.description) == ("e", "ZZ new text")
        assert [r.new_values for r in _bom_updates(db_session)] == [{"description": "ZZ new text"}]

    def test_null_is_ignored_not_stored(self, client, db_session, admin_headers, world):
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": None})
        assert response.status_code == 200, response.text
        assert response.json()["revision"] == "B"
        db_session.expire_all()
        assert db_session.get(BOM, world["draft"].id).revision == "B"
        assert _bom_updates(db_session) == []

    @pytest.mark.parametrize("sent, detail", [("  ", BOM_LABEL_BLANK_DETAIL), ("x" * 21, BOM_LABEL_TOO_LONG_DETAIL)])
    def test_a_bad_label_is_422(self, client, db_session, admin_headers, world, sent, detail):
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": sent})
        assert response.status_code == 422, response.text
        assert response.json()["detail"] == detail
        db_session.expire_all()
        assert db_session.get(BOM, world["draft"].id).revision == "B"

    def test_renaming_a_deleted_parts_draft_is_404(self, client, db_session, admin_headers, world):
        world["assembly"].is_deleted = True
        world["assembly"].is_active = False
        db_session.commit()
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": "C"})
        assert response.status_code == 404, response.text
        assert response.json()["detail"] == "Part not found"
        db_session.expire_all()
        assert db_session.get(BOM, world["draft"].id).revision == "B"

    def test_a_released_bom_still_refuses_a_rename_400(self, client, db_session, admin_headers, world):
        response = client.put(f"{API}/{world['released'].id}", headers=admin_headers, json={"revision": "C"})
        assert response.status_code == 400, response.text
        assert "only the description can be edited" in response.json()["detail"]

    def test_the_rename_locks_the_part_then_the_bom(self, client, db_session, admin_headers, world, locked):
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": "C"})
        assert response.status_code == 200, response.text
        assert locked[:2] == ["Part", "BOM"], locked

    def test_a_description_only_edit_takes_no_lock(self, client, db_session, admin_headers, world, locked):
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"description": "ZZ text"})
        assert response.status_code == 200, response.text
        assert locked == []

    def test_a_raw_key_clash_past_the_probe_is_the_same_409_with_nothing_saved(
        self, client, db_session, admin_headers, world, monkeypatch
    ):
        monkeypatch.setattr(bom_revision_service, "_bom_at_label", lambda *args, **kwargs: None)
        before = _labels(db_session, world["assembly"])
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": "A"})
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == _taken("A")
        assert _labels(db_session, world["assembly"]) == before
        assert _bom_updates(db_session) == []

    def test_the_normalized_index_refuses_a_twin_the_raw_key_would_allow(
        self, client, db_session, admin_headers, world, monkeypatch
    ):
        """A legacy spaced label ``"f "``: the raw key lets ``"F"`` in, migration 147's index does not."""
        _bom(db_session, world["assembly"], "f ")
        db_session.commit()
        monkeypatch.setattr(bom_revision_service, "_bom_at_label", lambda *args, **kwargs: None)
        before = _labels(db_session, world["assembly"])
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": "F"})
        assert response.status_code == 409, response.text
        assert response.json()["detail"] == _taken("F")
        assert _labels(db_session, world["assembly"]) == before
        assert _bom_updates(db_session) == []

    def test_the_probe_does_not_see_another_companys_boms(self, client, db_session, admin_headers, world):
        from app.models.company import Company

        db_session.add(Company(id=2, name="Company 2", slug="company-2", is_active=True))
        db_session.flush()
        theirs = Part(part_number=ASSEMBLY, name="theirs", part_type="assembly", unit_of_measure="each", company_id=2)
        db_session.add(theirs)
        db_session.flush()
        db_session.add(BOM(part_id=theirs.id, revision="C", status="draft", is_active=False, company_id=2))
        db_session.commit()
        response = client.put(f"{API}/{world['draft'].id}", headers=admin_headers, json={"revision": "C"})
        assert response.status_code == 200, response.text


# --------------------------------------------------------------------------- release and Unit Setup locks


def test_release_reads_the_bom_row_for_update(client, db_session, admin_headers, world, locked):
    response = client.post(f"{API}/{world['draft'].id}/release", headers=admin_headers)
    assert response.status_code == 200, response.text
    assert locked[0] == "BOM", locked
    assert "Part" not in locked  # release takes no part lock: no new ordering


def test_unit_setup_reconcile_locks_the_assembly_part_before_the_bom(db_session, world, locked):
    world["released"].is_active = False
    world["draft"].is_active = True
    db_session.commit()
    assert _existing_bom_for_reconcile(db_session, world["assembly"], 1, lock=True, rollback=False).id == (
        world["draft"].id
    )
    assert locked == ["Part", "BOM"], locked


def test_a_dry_run_reconcile_takes_no_lock(db_session, world, locked):
    world["released"].is_active = False
    world["draft"].is_active = True
    db_session.commit()
    _existing_bom_for_reconcile(db_session, world["assembly"], 1, lock=False, rollback=False)
    assert locked == []
