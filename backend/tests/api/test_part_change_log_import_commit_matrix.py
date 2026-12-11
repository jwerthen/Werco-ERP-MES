"""PR 4d brief, test matrix -- PLAN / COMMIT and SECURITY rows, through the real routes.

Synthetic workbooks only (``change_log_workbook_kit``); fictitious drawing numbers and initials.
Covers what ``test_part_change_log_import.py`` does not already pin: every group's mapping onto
4a entries and events (ENG / VER / SUG / RESP, Implemented linking its change), the 4b line
mapping (splice group, outsourced, supplied, hardware, quantity, name), half-filled and orphan
groups refusing the commit, reminders writing nothing, the 2-of-3 splice flag, a plan that
changed in the ERP after the preview (409), unknown / inactive / malformed initials maps (422),
a revision bump between imports, the required audit rows' content, all-or-nothing across sheets,
the archive caps at the route (400), and tenant isolation of refs, parts and customers.
"""

from __future__ import annotations

import io
import zipfile
from datetime import date
from typing import Dict

import pytest
from sqlalchemy.orm import Session

from app.models.audit_log import AuditLog
from app.models.bom import BOM, BOMItem
from app.models.part import Part
from app.models.part_change import PartChangeEntry, PartChangeEvent
from app.models.user import UserRole
from app.services import part_change_import_service as importer
from app.services.audit_service import AuditService, AuditWriteError
from tests.api.change_log_workbook_kit import (  # noqa: F401 - fixtures are used by name
    COMMIT,
    D1,
    D2,
    D3,
    XLSX,
    SheetSpec,
    api_token_headers,
    build,
    commit,
    customer,
    fixture_workbook,
    form,
    headers_for,
    import_ok,
    make_customer,
    messages,
    only_sheet,
    people,
    preview,
    row,
    state,
    unit,
)
from tests.api.kiosk_test_helpers import make_user

pytestmark = [pytest.mark.api, pytest.mark.requires_db]


def _entries(db: Session, part: Part):
    db.expire_all()
    return db.query(PartChangeEntry).filter(PartChangeEntry.part_id == part.id).order_by(PartChangeEntry.id).all()


def _events(db: Session, entry: PartChangeEntry) -> Dict[str, PartChangeEvent]:
    rows = db.query(PartChangeEvent).filter(PartChangeEvent.entry_id == entry.id).order_by(PartChangeEvent.id).all()
    return {event.kind: event for event in rows}


def _by_text(entries, text: str) -> PartChangeEntry:
    return next(entry for entry in entries if entry.description == text)


# --------------------------------------------------------------------------- group mapping


class TestGroupMapping:
    def test_the_full_fixture_commits_every_group(self, client, db_session, people, customer):
        body = import_ok(client, people, fixture_workbook(), customer.id, {"abc": people["quality"].id})
        assert [sheet["status"] for sheet in body["sheets"]] == ["ok", "ok", "ok"]
        assert body["written"]["parts"] >= 3 and body["written"]["entries"] == 2
        entries = _entries(db_session, unit(db_session))

        change = _by_text(entries, "Moved hole 1 in.")
        assert (change.kind, change.status, change.source) == ("engineering_change", "verified", "import")
        assert change.find_number == "1" and change.occurred_on == D1.date()
        # xyz is unmapped: the entry keeps the sheet's initials and names no user.
        assert change.legacy_initials == "xyz" and change.author_id is None
        assert change.import_source_ref == "ucl1|ZZ-100-TEST-A|1|eng|1"
        assert change.bom_item_id is not None and change.component_part_id is not None
        events = _events(db_session, change)
        assert set(events) == {"imported", "verified"}
        # abc IS mapped: the verification names the user and still keeps the sheet's initials.
        assert events["verified"].actor_id == people["quality"].id
        assert events["verified"].legacy_initials == "abc" and events["verified"].occurred_on == D2.date()

        suggestion = _by_text(entries, "Use a longer bolt")
        assert (suggestion.kind, suggestion.status) == ("floor_suggestion", "under_review")
        assert suggestion.response_text == "Checking stock" and suggestion.response_on == D2.date()
        assert suggestion.import_source_ref == "ucl1|ZZ-100-TEST-A|5|sug|1"
        events = _events(db_session, suggestion)
        assert set(events) == {"imported", "responded"}
        assert events["responded"].decision == "under_review"
        assert events["responded"].legacy_initials == "abc" and events["responded"].occurred_on == D2.date()

        # The whitespace-only G on item 3a and the "log it" reminder wrote nothing.
        assert {entry.find_number for entry in entries} == {"1", "5"}
        assert body["sheets"][0]["skipped_reminders"][0]["text"] == "log it"

    def test_a_recorded_change_has_only_an_imported_event(self, client, db_session, people, customer):
        import_ok(
            client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")])), customer.id
        )
        (entry,) = _entries(db_session, unit(db_session))
        assert entry.status == "recorded" and entry.verified_by is None
        assert set(_events(db_session, entry)) == {"imported"}

    def test_a_mapped_author_is_the_entry_author(self, client, db_session, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="XYZ")]))
        import_ok(client, people, content, customer.id, {"xyz": people["manager"].id})
        (entry,) = _entries(db_session, unit(db_session))
        assert entry.author_id == people["manager"].id and entry.legacy_initials == "XYZ"

    @pytest.mark.parametrize(
        "word, status, decision",
        [
            ("Open", "open", None),
            (None, "open", None),
            ("Approved", "approved", "approved"),
            ("Rejected", "rejected", "rejected"),
        ],
    )
    def test_suggestion_statuses(self, client, db_session, people, customer, word, status, decision):
        cells = dict(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", O=word)
        if decision:
            cells.update(P="Answered", Q=D2, R="abc")
        body = import_ok(client, people, build(SheetSpec(rows=[row(**cells)])), customer.id)
        (entry,) = _entries(db_session, unit(db_session))
        assert entry.status == status
        kinds = set(_events(db_session, entry))
        assert kinds == ({"imported", "responded"} if decision else {"imported"})
        if word is None:
            assert "blank_status" in {flag["kind"] for flag in body["sheets"][0]["flags"]}

    def test_implemented_links_the_change_on_the_same_row(self, client, db_session, people, customer):
        values = row(A=1, D=1, F="X", G="Did it", H=D2, I="abc", L="Do it", M=D1, N="xyz", O="Implemented")
        import_ok(client, people, build(SheetSpec(rows=[values])), customer.id)
        entries = _entries(db_session, unit(db_session))
        change, suggestion = _by_text(entries, "Did it"), _by_text(entries, "Do it")
        assert suggestion.status == "implemented" and suggestion.implemented_by_entry_id == change.id

    def test_implemented_links_a_change_imported_earlier(self, client, db_session, people, customer):
        """A re-run that adds the suggestion beside an already-imported change still links it."""
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Did it", H=D2, I="abc")])), customer.id)
        values = row(A=1, D=1, F="X", G="Did it", H=D2, I="abc", L="Do it", M=D1, N="xyz", O="Implemented")
        body = import_ok(client, people, build(SheetSpec(rows=[values])), customer.id)
        assert body["written"]["entries"] == 1
        entries = _entries(db_session, unit(db_session))
        assert _by_text(entries, "Do it").implemented_by_entry_id == _by_text(entries, "Did it").id

    def test_a_whole_unit_row_imports_with_no_find_number(self, client, db_session, people, customer):
        rows = [row(A=1, D=1, F="X"), row(A="UNIT", G="Repainted the frame", H=D1, I="xyz")]
        import_ok(client, people, build(SheetSpec(rows=rows)), customer.id)
        (entry,) = _entries(db_session, unit(db_session))
        assert entry.find_number is None and entry.import_source_ref == "ucl1|ZZ-100-TEST-A|UNIT|eng|1"

    def test_continuation_rows_get_occurrence_numbers(self, client, db_session, people, customer):
        rows = [
            row(A=1, D=1, F="X", G="First", H=D1, I="xyz"),
            row(A=1, G="Second", H=D2, I="xyz", L="Third", M=D3, N="abc"),
        ]
        import_ok(client, people, build(SheetSpec(rows=rows)), customer.id)
        refs = sorted(entry.import_source_ref for entry in _entries(db_session, unit(db_session)))
        assert refs == ["ucl1|ZZ-100-TEST-A|1|eng|1", "ucl1|ZZ-100-TEST-A|1|eng|2", "ucl1|ZZ-100-TEST-A|1|sug|1"]


# --------------------------------------------------------------------------- refusals at commit


class TestRefusals:
    @pytest.mark.parametrize(
        "values, fragment",
        [
            (row(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", O="Implemented"), "Implemented needs the change"),
            (row(A=1, D=1, F="X", J=D2, K="abc"), "G (the change) is blank"),
            (row(A=1, D=1, F="X", O="Approved", P="Agreed", Q=D2, R="abc"), "L (the suggestion) is blank"),
            (row(A=1, D=1, F="X", L="Do it", M=D1, N="xyz", P="Agreed", Q=D2), "R is blank"),
            (row(A=1, D=1, F="X", G="Changed", I="xyz"), "H is blank"),
            (row(A=1, D=1, F="X", G="Changed", H="March 4", I="xyz"), "is not a date"),
            (row(A=1, D=1, F="X", G="Changed", H=date(2030, 1, 1), I="xyz"), "is in the future"),
            (row(A=1, D=1, F="X", G="Changed", H=D1, I="x" * 21), "longer than 20"),
        ],
    )
    def test_an_error_row_blocks_the_sheet_at_preview_and_commit(
        self, client, db_session, people, customer, values, fragment
    ):
        content = build(SheetSpec(rows=[values]))
        sheet = only_sheet(preview(client, headers_for(people), content, customer.id))
        assert sheet["status"] == "error" and sheet["plan_hash"] is None
        assert any(fragment in message for message in messages(sheet["errors"])), sheet["errors"]
        before = state(db_session)
        body = preview(client, headers_for(people), content, customer.id).json()
        response = client.post(
            COMMIT,
            headers=headers_for(people),
            files={"file": ("x.xlsx", content, XLSX)},
            data=form(
                customer.id,
                sheet_names=[sheet["sheet_name"]],
                expected_source_hash=body["source_hash"],
                expected_plan_hashes={sheet["sheet_name"]: "0" * 64},
            ),
        )
        assert response.status_code == 409
        detail = response.json()["detail"]
        assert any(fragment in error["message"] for error in detail["errors"])
        assert state(db_session) == before

    def test_a_content_error_on_an_already_imported_group_is_not_re_judged(self, client, db_session, people, customer):
        """A group that is already in the ERP is skipped, so its cell content cannot block a re-run."""
        import_ok(
            client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")])), customer.id
        )
        sheet = only_sheet(
            preview(
                client,
                headers_for(people),
                build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H="soon", I="xyz")])),
                customer.id,
            )
        )
        assert sheet["status"] == "ok" and [entry["outcome"] for entry in sheet["entries"]] == ["already_imported"]

    def test_reminders_only_writes_no_entry(self, client, db_session, people, customer):
        rows = [row(A=1, D=1, F="X", G="log it"), row(A=2, D=1, F="Y", L="Something was changed")]
        body = import_ok(client, people, build(SheetSpec(rows=rows)), customer.id)
        assert body["written"]["entries"] == 0 and body["written"]["events"] == 0
        assert [reminder["text"] for reminder in body["sheets"][0]["skipped_reminders"]] == [
            "log it",
            "Something was changed",
        ]
        assert db_session.query(PartChangeEntry).count() == 0

    def test_the_splice_flag_names_the_two_matching_siblings_of_three(self, client, people, customer):
        rows = [
            row(A="8-1", D=1, E="SPLICED", F="ANGLE 3 x 48"),
            row(A="8-2", D=1, E="SPLICED", F="ANGLE 3 x 48"),
            row(A="8-3", D=1, E="SPLICED", F="ANGLE 3 x 24"),
        ]
        sheet = only_sheet(preview(client, headers_for(people), build(SheetSpec(rows=rows)), customer.id))
        (flag,) = [flag for flag in sheet["flags"] if flag["kind"] == "splice_same_size"]
        assert "8-1, 8-2" in flag["message"] and "8-3" not in flag["message"]
        assert sheet["status"] == "ok"  # a flag is shown, never an error

    def test_a_drawing_on_two_sheets_is_an_error(self, client, people, customer):
        content = build(
            SheetSpec(rows=[row(A=1, D=1, F="X")]),
            SheetSpec(rows=[row(A=1, D=1, F="X")], name="Copy of the unit"),
        )
        response = preview(client, headers_for(people), content, customer.id)
        assert [sheet["status"] for sheet in response.json()["sheets"]] == ["error", "error"]


# --------------------------------------------------------------------------- the unit part and BOM (4b)


class TestUnitAndBom:
    def test_line_mapping(self, client, db_session, people, customer):
        rows = [
            row(A="2-1", D=1, E="SPLICED", F="RAIL 4 x 96"),
            row(A="2-2", D=1, E="SPLICED", F="RAIL 4 x 48"),
            row(A=3, D=2, E="OUTSOURCED", F="PLATED BRACKET"),
            row(A=4, C="SUPPLIED", D=1, F="CUSTOMER MOTOR"),
            row(A=5, B="Hardware", D=6, F="BOLT 1/2-13"),
            row(A="6-1", D=1, F="LOOSE TAB"),
        ]
        body = import_ok(client, people, build(SheetSpec(rows=rows)), customer.id)
        assert body["written"]["bom_lines"] == 6
        flags = {flag["kind"] for flag in body["sheets"][0]["flags"]}
        assert "sub_item_not_spliced" in flags
        assembly = unit(db_session)
        assert assembly.customer_id == customer.id and assembly.revision == "0"
        bom = db_session.query(BOM).filter(BOM.part_id == assembly.id).one()
        assert str(bom.status.value if hasattr(bom.status, "value") else bom.status) == "draft"
        items = {item.find_number: item for item in db_session.query(BOMItem).filter(BOMItem.bom_id == bom.id)}
        assert items["2-1"].splice_group == "2" and items["2-2"].splice_group == "2"
        assert items["6-1"].splice_group in (None, "")
        assert items["3"].sourcing == "outsourced" and float(items["3"].quantity) == 2.0
        assert items["4"].sourcing == "customer_supplied"
        assert items["5"].line_type == "hardware" and float(items["5"].quantity) == 6.0
        names = {part.id: part.name for part in db_session.query(Part).all()}
        assert names[items["3"].component_part_id] == "PLATED BRACKET"

    @pytest.mark.xfail(
        strict=True,
        reason=(
            "DEFECT (reported, not fixed in the test slice): E=SPLICED on an item number with no '-' "
            "(e.g. 1) previews 'ok' with a plan_hash, but the commit is refused by 4b's splice-group "
            "rule; the preview must surface it so preview and commit agree."
        ),
    )
    def test_spliced_on_a_plain_item_number_is_caught_by_the_preview(self, client, db_session, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, E="SPLICED", F="STRAP 2 x 30")]))
        sheet = only_sheet(preview(client, headers_for(people), content, customer.id))
        if sheet["status"] == "ok":
            body = preview(client, headers_for(people), content, customer.id).json()
            assert commit(client, headers_for(people), content, customer.id, body).status_code == 200
        else:
            assert sheet["errors"]

    def test_a_released_bom_with_every_line_is_never_touched(self, client, db_session, people, customer):
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        db_session.query(BOM).update({"status": "released"})
        db_session.commit()
        rows = [row(A=1, D=1, F="X", G="Changed later", H=D2, I="xyz")]
        body = import_ok(client, people, build(SheetSpec(rows=rows)), customer.id)
        assert body["written"] == {"parts": 0, "bom_lines": 0, "entries": 1, "events": 1}
        assert body["sheets"][0]["bom_status"] == "released"

    def test_a_released_bom_missing_a_find_number_is_refused_not_rebound(self, client, db_session, people, customer):
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        db_session.query(BOM).update({"status": "released"})
        db_session.commit()
        sheet = only_sheet(
            preview(
                client,
                headers_for(people),
                build(SheetSpec(rows=[row(A=1, D=1, F="X"), row(A=2, D=1, F="NEW")])),
                customer.id,
            )
        )
        assert sheet["status"] == "error" and any("Unit setup" in m for m in messages(sheet["errors"]))

    def test_a_find_number_collision_shows_4b_refusal_text(self, client, db_session, people, customer):
        other = make_customer(db_session)
        db_session.add(
            Part(
                part_number="ZZ-100-TEST-A-1",
                name="Someone else's part",
                part_type="manufactured",
                unit_of_measure="each",
                revision="A",
                customer_id=other.id,
                is_active=True,
                company_id=1,
            )
        )
        db_session.commit()
        sheet = only_sheet(
            preview(client, headers_for(people), build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        )
        assert sheet["status"] == "error"
        assert any("ZZ-100-TEST-A-1 cannot be reused" in m for m in messages(sheet["errors"]))

    @pytest.mark.parametrize(
        "field, value, fragment",
        [("customer", None, "belongs to customer"), ("drawing_number", "ZZ-OTHER", "its drawing number is")],
    )
    def test_an_existing_unit_part_that_disagrees_is_a_sheet_error(
        self, client, db_session, people, customer, field, value, fragment
    ):
        other = make_customer(db_session)
        part = Part(
            part_number="ZZ-100-TEST-A",
            name="Unit",
            part_type="assembly",
            unit_of_measure="each",
            revision="0",
            customer_id=other.id if field == "customer" else customer.id,
            drawing_number=value if field == "drawing_number" else "ZZ-100-TEST-A",
            is_active=True,
            company_id=1,
        )
        db_session.add(part)
        db_session.commit()
        sheet = only_sheet(
            preview(client, headers_for(people), build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        )
        assert sheet["status"] == "error" and any(fragment in m for m in messages(sheet["errors"]))
        db_session.expire_all()
        assert db_session.get(Part, part.id).customer_id == (other.id if field == "customer" else customer.id)

    @staticmethod
    def _customer_flags(sheet: dict) -> list:
        return [flag for flag in sheet["flags"] if flag["kind"] == "unit_customer_not_set"]

    def test_a_customerless_unit_is_flagged_when_unit_setup_runs(self, client, db_session, people, customer):
        """Owner decision 2026-12-11: flag it, never link it. The BOM is missing a line, so Unit Setup plans."""
        part = Part(
            part_number="ZZ-100-TEST-A",
            name="Unit",
            part_type="assembly",
            unit_of_measure="each",
            revision="0",
            customer_id=None,
            drawing_number="ZZ-100-TEST-A",
            is_active=True,
            company_id=1,
        )
        db_session.add(part)
        db_session.commit()
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")]))
        before = state(db_session)
        sheet = only_sheet(preview(client, headers_for(people), content, customer.id))
        assert state(db_session) == before  # preview writes nothing
        assert sheet["status"] == "ok" and sheet["counts"]["lines_to_add"] == 1
        (flag,) = self._customer_flags(sheet)
        assert "has no customer" in flag["message"] and f"'{customer.name}'" in flag["message"]
        assert "will NOT link" in flag["message"]
        assert sheet["counts"]["flags"] == len(sheet["flags"])
        # Unit Setup's own warning stays too: _bind_conflicts also serves the plain BOM import and
        # the Unit Setup wizard, so it is deliberately not de-duplicated away.
        assert any("ZZ-100-TEST-A is not linked to a customer" in w["message"] for w in sheet["warnings"])
        import_ok(client, people, content, customer.id)
        db_session.expire_all()
        assert db_session.get(Part, part.id).customer_id is None

    def test_a_customerless_unit_is_flagged_when_the_bom_already_has_every_line(
        self, client, db_session, people, customer
    ):
        """No Unit Setup planned, so no Unit Setup warning: the flag is the only signal."""
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X")]))
        import_ok(client, people, content, customer.id)
        assembly = unit(db_session)
        assembly.customer_id, assembly.customer_name = None, None
        db_session.commit()
        rows = [row(A=1, D=1, F="X", G="Changed later", H=D2, I="xyz")]
        content = build(SheetSpec(rows=rows))
        before = state(db_session)
        sheet = only_sheet(preview(client, headers_for(people), content, customer.id))
        assert state(db_session) == before
        assert sheet["status"] == "ok" and sheet["counts"]["lines_to_add"] == 0
        assert sheet["warnings"] == []
        (flag,) = self._customer_flags(sheet)
        assert "ZZ-100-TEST-A has no customer" in flag["message"]
        body = import_ok(client, people, content, customer.id)
        assert body["written"]["parts"] == 0 and body["written"]["entries"] == 1
        assert unit(db_session).customer_id is None

    def test_a_unit_with_its_customer_is_not_flagged(self, client, db_session, people, customer):
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        sheet = only_sheet(
            preview(client, headers_for(people), build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        )
        assert sheet["status"] == "ok" and self._customer_flags(sheet) == []

    def test_a_unit_of_another_customer_is_still_refused_not_flagged(self, client, db_session, people, customer):
        other = make_customer(db_session)
        db_session.add(
            Part(
                part_number="ZZ-100-TEST-A",
                name="Unit",
                part_type="assembly",
                unit_of_measure="each",
                revision="0",
                customer_id=other.id,
                drawing_number="ZZ-100-TEST-A",
                is_active=True,
                company_id=1,
            )
        )
        db_session.commit()
        sheet = only_sheet(
            preview(client, headers_for(people), build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        )
        assert sheet["status"] == "error" and any("belongs to customer" in m for m in messages(sheet["errors"]))
        assert self._customer_flags(sheet) == []

    def test_a_deleted_unit_part_must_be_restored_first(self, client, db_session, people, customer):
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        assembly = unit(db_session)
        assembly.is_deleted = True
        db_session.commit()
        sheet = only_sheet(
            preview(client, headers_for(people), build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        )
        assert sheet["status"] == "error" and any("is deleted" in m for m in messages(sheet["errors"]))

    def test_a_revision_bump_between_imports_does_not_duplicate(self, client, db_session, people, customer):
        """The sheet renamed "Rev. 1" after a bump: refs carry no revision, so nothing re-imports."""
        rows = [row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")]
        import_ok(client, people, build(SheetSpec(rows=rows)), customer.id)
        assembly = unit(db_session)
        assembly.revision = "1"
        db_session.commit()
        before = state(db_session)
        body = import_ok(client, people, build(SheetSpec(revision="Rev. 1", rows=rows)), customer.id)
        assert body["written"] == {"parts": 0, "bom_lines": 0, "entries": 0, "events": 0}
        assert state(db_session) == before
        (entry,) = _entries(db_session, assembly)
        assert entry.part_revision == "0"  # keeps the revision of its first import

    def test_app_duplicate_matching_ignores_case_and_spacing(self, client, db_session, people, customer):
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        typed = client.post(
            "/api/v1/part-change-log",
            headers=headers_for(people, "admin"),
            json={
                "part_id": unit(db_session).id,
                "kind": "floor_suggestion",
                "description": "Round   the corners",
                "occurred_on": "2024-03-04",
                "find_number": "1",
            },
        )
        assert typed.status_code in (200, 201), typed.text
        rows = [row(A=1, D=1, F="X", L="round the CORNERS", M=D1, N="xyz", O="Open")]
        sheet = only_sheet(preview(client, headers_for(people), build(SheetSpec(rows=rows)), customer.id))
        assert [entry["outcome"] for entry in sheet["entries"]] == ["already_recorded"]
        # A different date is a different entry.
        rows = [row(A=1, D=1, F="X", L="round the CORNERS", M=D2, N="xyz", O="Open")]
        sheet = only_sheet(preview(client, headers_for(people), build(SheetSpec(rows=rows)), customer.id))
        assert [entry["outcome"] for entry in sheet["entries"]] == ["new"]

    def test_changed_text_under_an_imported_ref_warns_and_never_updates(self, client, db_session, people, customer):
        import_ok(
            client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Old text", H=D1, I="xyz")])), customer.id
        )
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="New text", H=D1, I="xyz")]))
        body = import_ok(client, people, content, customer.id)
        sheet = body["sheets"][0]
        assert [entry["outcome"] for entry in sheet["entries"]] == ["already_imported"]
        assert any("was not updated" in m for m in messages(sheet["warnings"]))
        (entry,) = _entries(db_session, unit(db_session))
        assert entry.description == "Old text"


# --------------------------------------------------------------------------- hashes and the initials map


class TestHashesAndMap:
    def test_a_plan_changed_in_the_erp_after_the_preview_is_409(self, client, db_session, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")]))
        body = preview(client, headers_for(people), content, customer.id).json()
        # Meanwhile someone types the same change into the app: the plan now says already_recorded.
        import_ok(client, people, build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        before = state(db_session)
        response = commit(client, headers_for(people), content, customer.id, body)
        assert response.status_code == 409 and "changed after the preview" in response.json()["detail"]
        assert state(db_session) == before

    def test_changed_file_bytes_are_409(self, client, db_session, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X")]))
        body = preview(client, headers_for(people), content, customer.id).json()
        other = build(SheetSpec(rows=[row(A=1, D=1, F="Y")]))
        before = state(db_session)
        response = commit(client, headers_for(people), other, customer.id, body)
        assert response.status_code == 409 and "not the one that was previewed" in response.json()["detail"]
        assert state(db_session) == before

    def test_a_different_customer_at_commit_is_409(self, client, db_session, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X")]))
        body = preview(client, headers_for(people), content, customer.id).json()
        response = commit(client, headers_for(people), content, make_customer(db_session).id, body)
        assert response.status_code == 409

    def test_the_resolved_user_is_part_of_the_plan_hash(self, client, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")]))
        first = only_sheet(preview(client, headers_for(people), content, customer.id, {"xyz": people["admin"].id}))
        second = only_sheet(preview(client, headers_for(people), content, customer.id, {"xyz": people["manager"].id}))
        third = only_sheet(preview(client, headers_for(people), content, customer.id))
        assert len({first["plan_hash"], second["plan_hash"], third["plan_hash"]}) == 3

    def test_an_unrelated_mapping_does_not_change_the_hash(self, client, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")]))
        bare = only_sheet(preview(client, headers_for(people), content, customer.id))
        extra = only_sheet(preview(client, headers_for(people), content, customer.id, {"qrs": people["admin"].id}))
        assert bare["plan_hash"] == extra["plan_hash"]

    @pytest.mark.parametrize("who", ["missing", "inactive", "foreign"])
    def test_an_unusable_user_in_the_map_is_422(self, client, db_session, people, customer, who):
        if who == "missing":
            user_id = 987654
        elif who == "inactive":
            user_id = make_user(db_session, role=UserRole.OPERATOR, is_active=False).id
        else:
            user_id = people["other_admin"].id
        response = preview(client, headers_for(people), build(), customer.id, {"xyz": user_id})
        assert response.status_code == 422 and str(user_id) in response.text

    @pytest.mark.parametrize(
        "raw",
        ['["xyz"]', "not json", '{"xyz": "12"}', '{"xyz": true}', '{"": 1}', '{"%s": null}' % ("x" * 21)],
    )
    def test_a_malformed_map_is_422(self, client, people, customer, raw):
        response = client.post(
            "/api/v1/part-change-log/import/preview",
            headers=headers_for(people),
            files={"file": ("x.xlsx", build(), XLSX)},
            data={"customer_id": str(customer.id), "initials_map": raw},
        )
        assert response.status_code == 422

    def test_a_map_is_case_insensitive(self, client, people, customer):
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="XyZ")]))
        sheet = only_sheet(preview(client, headers_for(people), content, customer.id, {"xyz": people["admin"].id}))
        assert [initials["user_id"] for initials in sheet["mapped_initials"]] == [people["admin"].id]
        assert sheet["unmapped_initials"] == []

    def test_unmapped_initials_are_counted(self, client, people, customer):
        rows = [
            row(A=1, D=1, F="X", G="a", H=D1, I="xyz", J=D2, K="abc"),
            row(A=2, D=1, F="Y", G="b", H=D1, I="xyz", L="c", M=D1, N="xyz"),
        ]
        sheet = only_sheet(preview(client, headers_for(people), build(SheetSpec(rows=rows)), customer.id))
        counts = {initials["initials"]: initials["count"] for initials in sheet["unmapped_initials"]}
        assert counts == {"abc": 1, "xyz": 3}

    @pytest.mark.parametrize(
        "names, hashes",
        [('"one"', "{}"), ("[]", "{}"), ('["A", "A"]', '{"A": "x"}'), ('["A"]', "{}"), ('["A"]', '["x"]')],
    )
    def test_a_malformed_selection_is_422(self, client, db_session, people, customer, names, hashes):
        content = build()
        body = preview(client, headers_for(people), content, customer.id).json()
        before = state(db_session)
        response = client.post(
            COMMIT,
            headers=headers_for(people),
            files={"file": ("x.xlsx", content, XLSX)},
            data={
                "customer_id": str(customer.id),
                "initials_map": "{}",
                "sheet_names": names,
                "expected_source_hash": body["source_hash"],
                "expected_plan_hashes": hashes,
            },
        )
        assert response.status_code == 422
        assert state(db_session) == before


# --------------------------------------------------------------------------- audit and atomicity


class TestAuditAndAtomicity:
    def test_every_entry_has_a_required_create_row_with_its_provenance(self, client, db_session, people, customer):
        content = build(
            SheetSpec(
                rows=[
                    row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz"),
                    row(A=2, D=1, F="Y", L="Suggest", M=D1, N="abc", O="Open"),
                ]
            )
        )
        body = import_ok(client, people, content, customer.id, {"abc": people["admin"].id})
        rows = (
            db_session.query(AuditLog)
            .filter(AuditLog.resource_type == "part_change_entry", AuditLog.action == "CREATE")
            .order_by(AuditLog.id)
            .all()
        )
        assert len(rows) == 2
        by_ref = {row_.new_values["import_source_ref"]: row_ for row_ in rows}
        change = by_ref["ucl1|ZZ-100-TEST-A|1|eng|1"]
        assert change.new_values["source"] == "import" and change.new_values["legacy_initials"] == "xyz"
        extra = change.extra_data
        assert extra["source"] == "change_log_import" and extra["sheet"] == "ZZ-100-TEST-A Rev. 0"
        assert extra["row"] == 6 and extra["source_hash"] == body["source_hash"]
        assert extra["legacy_initials"] == "xyz" and extra["initials_mapped"] is False
        assert by_ref["ucl1|ZZ-100-TEST-A|2|sug|1"].extra_data["initials_mapped"] is True
        (summary,) = db_session.query(AuditLog).filter(AuditLog.resource_type == "part_change_log_import").all()
        assert summary.action == "IMPORT" and summary.new_values["entries"] == 2
        assert summary.extra_data["unmapped_initials"] == ["xyz"]

    def test_audit_rows_are_written_after_every_data_row(self, client, db_session, people, customer):
        """The audit chain lock is global: every audit row of the import comes after its last write."""
        before_max = db_session.query(AuditLog.id).order_by(AuditLog.id.desc()).limit(1).scalar() or 0
        import_ok(client, people, fixture_workbook(), customer.id)
        actions = [
            (row_.resource_type, row_.action)
            for row_ in db_session.query(AuditLog).filter(AuditLog.id > before_max).order_by(AuditLog.id)
        ]
        assert actions[-1] == ("part_change_log_import", "IMPORT")
        entry_creates = [i for i, value in enumerate(actions) if value == ("part_change_entry", "CREATE")]
        others = [
            i for i, value in enumerate(actions) if value[0] not in ("part_change_entry", "part_change_log_import")
        ]
        assert entry_creates and others and max(others) < min(entry_creates)  # 4b's rows, then entries, then IMPORT

    def test_a_preview_by_itself_writes_no_audit_row(self, client, db_session, people, customer):
        before = state(db_session)
        assert preview(client, headers_for(people), fixture_workbook(), customer.id).status_code == 200
        assert state(db_session) == before

    def test_two_good_sheets_one_stale_hash_write_nothing(self, client, db_session, people, customer):
        content = build(
            SheetSpec(rows=[row(A=1, D=1, F="X", G="a", H=D1, I="xyz")]),
            SheetSpec(drawing="ZZ-200-TEST-A", rows=[row(A=1, D=1, F="Y", G="b", H=D1, I="xyz")]),
        )
        body = preview(client, headers_for(people), content, customer.id).json()
        assert [sheet["status"] for sheet in body["sheets"]] == ["ok", "ok"]
        body["sheets"][1]["plan_hash"] = "f" * 64
        before = state(db_session)
        response = commit(client, headers_for(people), content, customer.id, body)
        assert response.status_code == 409 and "ZZ-200-TEST-A Rev. 0" in response.json()["detail"]
        assert state(db_session) == before

    def test_selecting_one_sheet_imports_only_that_sheet(self, client, db_session, people, customer):
        content = build(
            SheetSpec(rows=[row(A=1, D=1, F="X", G="a", H=D1, I="xyz")]),
            SheetSpec(drawing="ZZ-200-TEST-A", rows=[row(A=1, D=1, F="Y", G="b", H=D1, I="xyz")]),
        )
        body = import_ok(client, people, content, customer.id, sheets=["ZZ-100-TEST-A Rev. 0"])
        assert [sheet["sheet_name"] for sheet in body["sheets"]] == ["ZZ-100-TEST-A Rev. 0"]
        assert db_session.query(Part).filter(Part.part_number == "ZZ-200-TEST-A").count() == 0

    def test_an_error_on_an_unselected_sheet_does_not_block(self, client, db_session, people, customer):
        content = build(
            SheetSpec(rows=[row(A=1, D=1, F="X")]),
            SheetSpec(drawing="ZZ-200-TEST-A", rows=[row(A=1, D=1, F="Y", G="Half", I="xyz")]),
        )
        body = import_ok(client, people, content, customer.id, sheets=["ZZ-100-TEST-A Rev. 0"])
        assert body["written"]["bom_lines"] == 1

    def test_an_audit_failure_across_two_sheets_saves_nothing(self, client, db_session, people, customer, monkeypatch):
        content = build(
            SheetSpec(rows=[row(A=1, D=1, F="X", G="a", H=D1, I="xyz")]),
            SheetSpec(drawing="ZZ-200-TEST-A", rows=[row(A=1, D=1, F="Y", G="b", H=D1, I="xyz")]),
        )
        body = preview(client, headers_for(people), content, customer.id).json()
        before = state(db_session)
        calls = {"n": 0}
        real = AuditService.log_required

        def fail_late(self, *args, **kwargs):
            calls["n"] += 1
            if calls["n"] >= 3:  # after some rows were queued: the failure must still roll back everything
                raise AuditWriteError("audit store down")
            return real(self, *args, **kwargs)

        monkeypatch.setattr(AuditService, "log_required", fail_late)
        response = commit(client, headers_for(people), content, customer.id, body)
        assert response.status_code == 503
        assert state(db_session) == before


# --------------------------------------------------------------------------- security


class TestSecurity:
    def test_an_oversized_upload_is_400(self, client, db_session, people, customer):
        content = b"PK" + b"\0" * importer.MAX_IMPORT_FILE_BYTES
        response = preview(client, headers_for(people), content, customer.id)
        assert response.status_code in (400, 413)

    def test_a_zip_bomb_is_400_at_both_routes(self, client, db_session, people, customer):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("[Content_Types].xml", "<Types/>")
            archive.writestr("xl/workbook.xml", "<workbook/>")
            archive.writestr("xl/worksheets/sheet1.xml", b"0" * (5 * 1024 * 1024))
        content = buffer.getvalue()
        assert preview(client, headers_for(people), content, customer.id).status_code == 400
        before = state(db_session)
        response = client.post(
            COMMIT,
            headers=headers_for(people),
            files={"file": ("x.xlsx", content, XLSX)},
            data=form(
                customer.id,
                sheet_names=["S"],
                expected_source_hash=importer.source_hash(content),
                expected_plan_hashes={"S": "x"},
            ),
        )
        assert response.status_code == 400
        assert state(db_session) == before

    @pytest.mark.parametrize(
        "content",
        [b"name,qty\nX,1\n", b"%PDF-1.4 not a sheet", b"\xd0\xcf\x11\xe0legacy-xls"],
    )
    def test_non_xlsx_is_400(self, client, people, customer, content):
        assert preview(client, headers_for(people), content, customer.id).status_code == 400

    @pytest.mark.parametrize("role", ["quality", "supervisor", "operator", "viewer", "granted_supervisor"])
    def test_non_import_roles_are_refused_the_commit_too(self, client, db_session, people, customer, role):
        content = build()
        body = preview(client, headers_for(people), content, customer.id).json()
        before = state(db_session)
        assert commit(client, headers_for(people, role), content, customer.id, body).status_code == 403
        assert state(db_session) == before

    def test_an_admin_held_full_token_is_refused_both_routes(self, client, db_session, people, customer):
        holder = make_user(db_session, role=UserRole.ADMIN)
        headers = api_token_headers(client, people, holder)
        content = build()
        assert preview(client, headers, content, customer.id).status_code == 403
        body = preview(client, headers_for(people), content, customer.id).json()
        assert commit(client, headers, content, customer.id, body).status_code == 403

    def test_a_ref_imported_by_another_company_is_not_already_imported_here(self, client, db_session, people, customer):
        foreign_customer = make_customer(db_session, company_id=2)
        content = build(SheetSpec(rows=[row(A=1, D=1, F="X", G="Changed", H=D1, I="xyz")]))
        import_ok(client, people, content, foreign_customer.id, key="other_admin")
        sheet = only_sheet(preview(client, headers_for(people), content, customer.id))
        assert sheet["unit_part_exists"] is False
        assert [entry["outcome"] for entry in sheet["entries"]] == ["new"]
        body = import_ok(client, people, content, customer.id)
        assert body["written"]["entries"] == 1
        mine, theirs = unit(db_session, company_id=1), unit(db_session, company_id=2)
        assert mine.id != theirs.id
        assert {e.company_id for e in _entries(db_session, mine)} == {1}
        assert {e.company_id for e in _entries(db_session, theirs)} == {2}

    def test_another_companys_customer_is_404_on_commit(self, client, db_session, people, customer):
        foreign_customer = make_customer(db_session, company_id=2)
        content = build()
        body = preview(client, headers_for(people), content, customer.id).json()
        before = state(db_session)
        response = commit(client, headers_for(people), content, foreign_customer.id, body)
        assert response.status_code == 404
        assert state(db_session) == before

    def test_another_companys_user_in_the_map_is_422_on_commit(self, client, db_session, people, customer):
        content = build()
        body = preview(client, headers_for(people), content, customer.id).json()
        before = state(db_session)
        response = commit(client, headers_for(people), content, customer.id, body, {"xyz": people["other_admin"].id})
        assert response.status_code == 422
        assert state(db_session) == before

    def test_the_preview_never_discloses_another_companys_part(self, client, db_session, people, customer):
        foreign_customer = make_customer(db_session, company_id=2)
        import_ok(
            client,
            people,
            build(SheetSpec(rows=[row(A=1, D=1, F="Secret name")])),
            foreign_customer.id,
            key="other_admin",
        )
        sheet = only_sheet(
            preview(client, headers_for(people), build(SheetSpec(rows=[row(A=1, D=1, F="X")])), customer.id)
        )
        assert sheet["unit_part_id"] is None and "Secret name" not in str(sheet)
        assert all(line["existing_part_id"] is None for line in sheet["lines"])
