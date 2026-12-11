"""Global search by drawing number, BOM find number (``bom_line``) and documents (PR 3b).

The three additions and the rules they must hold:

* **Drawing number** is a part-branch field: an exact hit ranks first and says so in the
  subtitle (``<name> · Dwg <drawing #>``); a deleted or inactive part stays out.
* **``bom_line``** matches a find number, never a contains-LIKE: "29" finds line 29 and its splice
  pieces (29-1.., or rows whose ``splice_group`` is 29) but never 290 or 129; "<parent PN> <find>"
  finds that one line. Every joined table (BOM, parent part, child part) is tenant-scoped and
  tombstone-filtered on its own, because ``add()`` scopes only the branch's first model.
* **``document``** carries the access-level rule INSIDE the branch WHERE: a document the caller
  may not open is indistinguishable from one that does not exist -- the response bytes
  (results, total, categories, has_more, every page) are identical with and without it. A
  read-only API token gets no document branch; Copilot (``model_bound``) never sees
  export-controlled documents, even for an export-authorized user; AI-external tokens stay 403.

All data is fictitious (ACME-*, SPEC-*).
"""

from __future__ import annotations

from typing import Dict, Iterable, List, Optional

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.models.bom import BOM, BOMItem
from app.models.document import Document, DocumentType
from app.models.part import Part
from app.models.user import User, UserRole
from app.services.copilot_service import _tool_search_erp
from app.services.search_service import _search_statement
from tests.api.kiosk_test_helpers import bearer, ensure_company, make_user, user_headers

pytestmark = [pytest.mark.api, pytest.mark.requires_db]

SEARCH = "/api/v1/search/"
API_TOKENS = "/api/v1/api-tokens/"
STANDARD = "standard"
RESTRICTED = "restricted"
EXPORT = "export_controlled"


# --------------------------------------------------------------------------- builders


def add_part(db: Session, number: str, *, company_id: int = 1, name: str = "Search fixture", **kwargs) -> Part:
    ensure_company(db, company_id)
    part = Part(company_id=company_id, part_number=number, name=name, part_type="manufactured", **kwargs)
    db.add(part)
    db.flush()
    return part


def add_bom(db: Session, parent: Part, *, company_id: Optional[int] = None, **kwargs) -> BOM:
    bom = BOM(
        company_id=parent.company_id if company_id is None else company_id,
        part_id=parent.id,
        revision=kwargs.pop("revision", "A"),
        is_active=kwargs.pop("is_active", True),
        **kwargs,
    )
    db.add(bom)
    db.flush()
    return bom


_item = {"n": 0}


def add_line(
    db: Session,
    bom: BOM,
    child: Part,
    find: Optional[str],
    *,
    splice_group: Optional[str] = None,
    company_id: Optional[int] = None,
) -> BOMItem:
    _item["n"] += 1
    line = BOMItem(
        company_id=bom.company_id if company_id is None else company_id,
        bom_id=bom.id,
        component_part_id=child.id,
        item_number=_item["n"] * 10,
        quantity=1.0,
        item_type="make",
        line_type="component",
        find_number=find,
        splice_group=splice_group,
    )
    db.add(line)
    db.flush()
    return line


def add_doc(
    db: Session,
    number: str,
    title: str,
    level: str = STANDARD,
    *,
    company_id: int = 1,
    revision: str = "A",
    status: str = "released",
    previous_revision_id: Optional[int] = None,
) -> Document:
    ensure_company(db, company_id)
    document = Document(
        company_id=company_id,
        document_number=number,
        title=title,
        revision=revision,
        document_type=DocumentType.SPECIFICATION,
        status=status,
        access_level=level,
        previous_revision_id=previous_revision_id,
    )
    db.add(document)
    db.flush()
    return document


def search(client: TestClient, headers: dict, q: str, **params):
    response = client.get(SEARCH, headers=headers, params={"q": q, **params})
    assert response.status_code == 200, response.text
    return response


def body(client: TestClient, headers: dict, q: str, **params) -> dict:
    return search(client, headers, q, **params).json()


def mint_token(client: TestClient, admin_headers: dict, user: User, **extra) -> str:
    response = client.post(
        API_TOKENS, json={"user_id": user.id, "label": f"search bot {user.id}", **extra}, headers=admin_headers
    )
    assert response.status_code == 201, response.text
    return response.json()["token"]


def assert_empty(result: dict) -> None:
    assert result["results"] == []
    assert result["total"] == 0
    assert result["categories"] == {}
    assert result["has_more"] is False


# --------------------------------------------------------------------------- 1-2 drawing number


def test_exact_drawing_number_ranks_first_with_a_dwg_subtitle(client, auth_headers, db_session):
    target = add_part(db_session, "ACME-100", name="Bracket", drawing_number="DWG-ACME-100")
    # Its part NUMBER starts with the query: a title-prefix hit (rank 2), below the drawing match.
    prefixed = add_part(db_session, "DWG-ACME-100-SPARE", name="Spare bracket")
    db_session.commit()

    result = body(client, auth_headers, "DWG-ACME-100", types="part")
    assert [hit["id"] for hit in result["results"]] == [target.id, prefixed.id]
    assert result["results"][0]["subtitle"] == "Bracket · Dwg DWG-ACME-100"
    # A hit that did not come from the drawing number keeps the plain name subtitle.
    assert result["results"][1]["subtitle"] == "Spare bracket"
    # Case-insensitive, still exact.
    assert body(client, auth_headers, "dwg-acme-100", types="part")["results"][0]["id"] == target.id


def test_a_drawing_substring_hit_also_says_dwg(client, auth_headers, db_session):
    add_part(db_session, "ACME-101", name="Gusset", drawing_number="DWG-ACME-101")
    db_session.commit()
    hit = body(client, auth_headers, "ACME-101", types="part")["results"][0]
    assert hit["subtitle"] == "Gusset · Dwg DWG-ACME-101"


@pytest.mark.parametrize("state", ["deleted", "inactive"])
def test_a_deleted_or_inactive_part_is_not_found_by_drawing_number(client, auth_headers, db_session, state):
    part = add_part(db_session, "ACME-102", drawing_number="DWG-GONE-102")
    if state == "deleted":
        part.is_deleted = True
    else:
        part.is_active = False
    db_session.commit()
    assert_empty(body(client, auth_headers, "DWG-GONE-102"))


# --------------------------------------------------------------------------- 3-7 bom_line


def _assembly(db: Session, number: str = "ACME-100", revision: str = "B", company_id: int = 1):
    parent = add_part(db, number, revision=revision, company_id=company_id)
    return parent, add_bom(db, parent)


def test_find_29_matches_29_and_its_splice_pieces_never_290_or_129(client, auth_headers, db_session):
    _parent, bom = _assembly(db_session)
    wanted = {}
    for find in ("29", "29-1", "29-2", "29-3", "29-4"):
        child = add_part(db_session, f"ACME-C{find.replace('-', 'S')}")
        add_line(db_session, bom, child, find)
        wanted[find] = child
    for find in ("290", "129"):
        add_line(db_session, bom, add_part(db_session, f"ACME-X{find}"), find)
    # A part whose NUMBER merely starts with 29: a title-prefix hit (rank 2).
    plate = add_part(db_session, "29-PLATE")
    db_session.commit()

    result = body(client, auth_headers, "29", types="bom_line")
    assert result["total"] == 5
    assert result["categories"] == {"bom_line": 5}
    assert {hit["id"] for hit in result["results"]} == {child.id for child in wanted.values()}
    # The exact find number first; the splice pieces after it.
    assert result["results"][0]["id"] == wanted["29"].id
    assert result["results"][0]["url"] == f"/parts/{wanted['29'].id}"
    assert result["results"][0]["icon"] == "list"

    # Across types: every BOM line outranks the part that only starts with "29".
    mixed = body(client, auth_headers, "29", limit=50)["results"]
    positions = {(hit["type"], hit["id"]): index for index, hit in enumerate(mixed)}
    plate_at = positions[("part", plate.id)]
    assert all(positions[("bom_line", child.id)] < plate_at for child in wanted.values())


def test_parent_number_plus_find_number_is_exactly_one_line(client, auth_headers, db_session):
    _parent, bom = _assembly(db_session, "ACME-100", revision="B")
    _other, other_bom = _assembly(db_session, "ACME-200", revision="C")
    target_child = add_part(db_session, "ACME-110")
    add_line(db_session, bom, target_child, "29-2")
    add_line(db_session, bom, add_part(db_session, "ACME-111"), "29")
    add_line(db_session, other_bom, add_part(db_session, "ACME-210"), "29-2")
    db_session.commit()

    result = body(client, auth_headers, "ACME-100 29-2")
    assert result["total"] == 1
    assert result["categories"] == {"bom_line": 1}
    (hit,) = result["results"]
    assert hit["id"] == target_child.id
    assert hit["title"] == "ACME-110"
    # "Rev" is the PARENT PART's revision.
    assert hit["subtitle"] == "Find #29-2 in ACME-100 Rev B"


def test_a_splice_group_finds_its_children(client, auth_headers, db_session):
    _parent, bom = _assembly(db_session)
    splice_parent = add_part(db_session, "ACME-131")
    add_line(db_session, bom, splice_parent, "31")
    pieces = [add_part(db_session, f"ACME-131{suffix}") for suffix in ("A", "B")]
    for piece, find in zip(pieces, ("31A", "31B")):
        add_line(db_session, bom, piece, find, splice_group="31")
    add_line(db_session, bom, add_part(db_session, "ACME-132"), "32", splice_group="32")
    db_session.commit()

    result = body(client, auth_headers, "31", types="bom_line")
    assert result["total"] == 3
    assert result["results"][0]["id"] == splice_parent.id
    assert {hit["id"] for hit in result["results"][1:]} == {piece.id for piece in pieces}


def test_the_same_child_on_two_lines_pages_stably_and_disjointly(client, auth_headers, db_session):
    _first, first_bom = _assembly(db_session, "ACME-300")
    _second, second_bom = _assembly(db_session, "ACME-400")
    child = add_part(db_session, "ACME-COMMON")
    add_line(db_session, first_bom, child, "40")
    add_line(db_session, second_bom, child, "40")
    db_session.commit()

    def pages() -> List[str]:
        out = []
        for offset in (0, 1):
            page = body(client, auth_headers, "40", types="bom_line", limit=1, offset=offset)
            assert page["total"] == 2
            assert page["has_more"] is (offset == 0)
            (hit,) = page["results"]
            assert hit["id"] == child.id
            out.append(hit["subtitle"])
        return out

    first = pages()
    assert sorted(first) == ["Find #40 in ACME-300 Rev B", "Find #40 in ACME-400 Rev B"]
    for _ in range(3):
        assert pages() == first


@pytest.mark.parametrize("state", ["bom_deleted", "bom_inactive", "parent_deleted", "child_deleted", "child_inactive"])
def test_a_tombstoned_link_hides_the_bom_line_everywhere(client, auth_headers, db_session, state):
    parent, bom = _assembly(db_session, "ACME-500")
    child = add_part(db_session, "ACME-510")
    add_line(db_session, bom, child, "77")
    if state == "bom_deleted":
        bom.is_deleted = True
    elif state == "bom_inactive":
        bom.is_active = False
    elif state == "parent_deleted":
        parent.is_deleted = True
    elif state == "child_deleted":
        child.is_deleted = True
    else:
        child.is_active = False
    db_session.commit()
    # Types omitted: no branch, and no count, may mention it.
    assert_empty(body(client, auth_headers, "77"))
    assert_empty(body(client, auth_headers, "77", types="bom_line"))


def test_the_live_bom_line_is_found_before_tombstoning(client, auth_headers, db_session):
    """The positive control for the parametrized test above: the fixture is findable when live."""
    _parent, bom = _assembly(db_session, "ACME-500")
    child = add_part(db_session, "ACME-510")
    add_line(db_session, bom, child, "77")
    db_session.commit()
    assert body(client, auth_headers, "77")["categories"] == {"bom_line": 1}


# --------------------------------------------------------------------------- 8-9 tenancy


def test_another_tenants_find_numbers_and_documents_are_invisible(client, auth_headers, db_session):
    _parent, bom = _assembly(db_session, "ACME-600", company_id=2)
    add_line(db_session, bom, add_part(db_session, "ACME-610", company_id=2), "29")
    # document_number is globally unique, so B's number shares the prefix and B's title is equal.
    add_doc(db_session, "SPEC-600-B", "Shared weld spec", company_id=2)
    db_session.commit()

    for q in ("29", "ACME-600 29", "SPEC-600", "Shared weld spec"):
        assert_empty(body(client, auth_headers, q))
        assert_empty(body(client, auth_headers, q, types="bom_line,document"))
    # Positive control: tenant B's own Manager finds them.
    b_manager = user_headers(make_user(db_session, company_id=2, role=UserRole.MANAGER))
    assert body(client, b_manager, "29", types="bom_line")["total"] == 1
    assert body(client, b_manager, "Shared weld spec", types="document")["total"] == 1


@pytest.mark.parametrize("foreign", ["child", "parent"])
def test_a_bom_line_pointing_at_another_tenants_part_is_invisible(client, auth_headers, db_session, foreign):
    foreign_part = add_part(db_session, "ACME-FOREIGN", company_id=2)
    if foreign == "child":
        _parent, bom = _assembly(db_session, "ACME-700")
        add_line(db_session, bom, foreign_part, "55")
    else:
        # Tenant A's BOM row whose parent part belongs to tenant B.
        bom = add_bom(db_session, foreign_part, company_id=1)
        add_line(db_session, bom, add_part(db_session, "ACME-710"), "55")
    db_session.commit()
    assert_empty(body(client, auth_headers, "55", types="bom_line"))
    assert "bom_line" not in body(client, auth_headers, "55")["categories"]


# --------------------------------------------------------------------------- 10-11 hidden documents


HIDDEN_QUERIES = (
    # (q, extra params) -- by number prefix, by exact number, by title, by exact title,
    # types omitted and types=document, and limit=1 pages walking past the hidden row.
    *[
        ({"q": q}, types)
        for q in ("SPEC-100", "SPEC-100-2", "Weld spec", "Weld spec 2")
        for types in (None, "document")
    ],
    *[({"q": "SPEC-100", "limit": 1, "offset": offset}, types) for offset in range(4) for types in (None, "document")],
    *[({"q": "Weld spec", "limit": 1, "offset": offset}, types) for offset in range(4) for types in (None, "document")],
)


def _responses(client: TestClient, headers: dict) -> Dict[str, bytes]:
    out = {}
    for params, types in HIDDEN_QUERIES:
        request = dict(params)
        if types is not None:
            request["types"] = types
        response = client.get(SEARCH, headers=headers, params=request)
        assert response.status_code == 200, response.text
        out[repr(sorted(request.items()))] = response.content
    return out


def _hidden_cases(db: Session) -> Dict[str, tuple]:
    """case -> (level, caller who may not open it, caller who may)."""
    operator = make_user(db, role=UserRole.OPERATOR)
    supervisor = make_user(db, role=UserRole.SUPERVISOR)
    uncleared_manager = make_user(db, role=UserRole.MANAGER)
    cleared_manager = make_user(db, role=UserRole.MANAGER)
    cleared_manager.export_authorized = True
    # Export-authorized in its HOME company (2) and switched into company 1: the grant does not travel.
    ensure_company(db, 2)
    platform = make_user(db, company_id=2, role=UserRole.PLATFORM_ADMIN)
    platform.export_authorized = True
    db.commit()
    return {
        "restricted_vs_operator": (RESTRICTED, user_headers(operator), user_headers(supervisor)),
        "export_vs_unauthorized": (EXPORT, user_headers(uncleared_manager), user_headers(cleared_manager)),
        "export_vs_other_company_grant": (
            EXPORT,
            user_headers(platform, active_company_id=1),
            user_headers(cleared_manager),
        ),
    }


@pytest.mark.parametrize("case", ["restricted_vs_operator", "export_vs_unauthorized", "export_vs_other_company_grant"])
def test_a_hidden_document_leaves_the_response_byte_identical(client, db_session, case):
    level, hidden_from, allowed = _hidden_cases(db_session)[case]
    # Visible neighbours on both sides of the hidden one, by number and by title.
    add_doc(db_session, "SPEC-100-1", "Weld spec 1")
    add_doc(db_session, "SPEC-100-3", "Weld spec 3")
    add_doc(db_session, "SPEC-100-4", "Weld spec 4")
    db_session.commit()

    baseline = _responses(client, hidden_from)
    # Non-vacuous: the baseline really has visible matches and pages.
    assert body(client, hidden_from, "SPEC-100")["categories"] == {"document": 3}

    hidden = add_doc(db_session, "SPEC-100-2", "Weld spec 2", level)
    db_session.commit()

    after = _responses(client, hidden_from)
    for key, content in baseline.items():
        assert after[key] == content, key

    # Positive control: a caller who may open it finds it, interleaved, and counted.
    seen = body(client, allowed, "SPEC-100")
    assert seen["categories"] == {"document": 4}
    assert [hit["title"] for hit in seen["results"]] == ["SPEC-100-1", "SPEC-100-2", "SPEC-100-3", "SPEC-100-4"]
    assert body(client, allowed, "Weld spec 2", types="document")["results"][0]["id"] == hidden.id


# --------------------------------------------------------------------------- 12 copilot (model-bound)


def test_copilot_search_never_returns_export_controlled_documents(client, db_session):
    manager = make_user(db_session, role=UserRole.MANAGER)
    manager.export_authorized = True
    restricted = add_doc(db_session, "SPEC-200-R", "Gear spec restricted", RESTRICTED)
    exported = add_doc(db_session, "SPEC-200-X", "Gear spec export", EXPORT)
    db_session.commit()

    # Positive control: the person opens both through the HTTP search.
    person = body(client, user_headers(manager), "SPEC-200", types="document")
    assert {hit["id"] for hit in person["results"]} == {restricted.id, exported.id}

    for types in (None, ["document"]):
        tool = _tool_search_erp(db=db_session, company_id=1, user=manager, query="SPEC-200", types=types)
        data = tool["data"]
        ids = {hit["id"] for hit in data["results"] if hit["type"] == "document"}
        assert ids == {restricted.id}
        assert data["categories"] == {"document": 1}
        assert data["total"] == 1
        assert exported.id not in {ref["id"] for ref in tool["references"] if ref["type"] == "document"}
    # Even by the exact number / title.
    for q in ("SPEC-200-X", "Gear spec export"):
        tool = _tool_search_erp(db=db_session, company_id=1, user=manager, query=q)
        assert tool["data"]["results"] == []
        assert tool["data"]["total"] == 0


def test_copilot_search_offers_bom_lines(db_session, test_user):
    _parent, bom = _assembly(db_session, "ACME-800")
    child = add_part(db_session, "ACME-810")
    add_line(db_session, bom, child, "12")
    db_session.commit()
    tool = _tool_search_erp(db=db_session, company_id=1, user=test_user, query="ACME-800 12")
    assert [(hit["type"], hit["id"]) for hit in tool["data"]["results"]] == [("bom_line", child.id)]


# --------------------------------------------------------------------------- 13-14 API tokens


def test_a_read_only_token_gets_no_document_branch(client, admin_headers, auth_headers, test_user, db_session):
    add_doc(db_session, "SPEC-300-1", "Paint spec")
    add_part(db_session, "SPEC-300-PART")
    db_session.commit()
    token = mint_token(client, admin_headers, test_user, scope="read_only", ai_external=False)

    # Positive control: the same user, signed in, finds the document.
    assert body(client, auth_headers, "SPEC-300")["categories"] == {"document": 1, "part": 1}

    narrowed = body(client, bearer(token), "SPEC-300")
    assert "document" not in narrowed["categories"]
    assert all(hit["type"] != "document" for hit in narrowed["results"])
    assert narrowed["categories"] == {"part": 1}
    assert narrowed["total"] == 1
    assert_empty(body(client, bearer(token), "SPEC-300", types="document"))
    assert_empty(body(client, bearer(token), "Paint spec", types="document"))


def test_an_ai_external_token_is_still_refused_search(client, admin_headers, test_user, db_session):
    add_doc(db_session, "SPEC-301-1", "Primer spec")
    db_session.commit()
    token = mint_token(client, admin_headers, test_user, scope="read_only")  # ai_external defaults on
    for params in ({"q": "SPEC-301"}, {"q": "29", "types": "bom_line"}, {"q": "SPEC-301", "types": "document"}):
        assert client.get(SEARCH, headers=bearer(token), params=params).status_code == 403


# --------------------------------------------------------------------------- 15 revisions / obsolete


def test_a_visible_rev_a_survives_a_hidden_rev_b(client, operator_headers, db_session):
    rev_a = add_doc(db_session, "SPEC-400-A", "Anodize spec", STANDARD, revision="A", status="obsolete")
    add_doc(
        db_session,
        "SPEC-400-B",
        "Anodize spec",
        RESTRICTED,
        revision="B",
        previous_revision_id=rev_a.id,
    )
    db_session.commit()
    for q in ("SPEC-400", "Anodize spec"):
        result = body(client, operator_headers, q, types="document")
        assert [hit["id"] for hit in result["results"]] == [rev_a.id]
        assert result["total"] == 1
        # Obsolete revisions are included, tagged in the subtitle.
        assert result["results"][0]["subtitle"] == "Anodize spec · Rev A · obsolete"
        assert result["results"][0]["url"] == f"/documents?document={rev_a.id}"
        assert result["results"][0]["icon"] == "document"


# --------------------------------------------------------------------------- 16 literal wildcards


def test_wildcards_and_backslashes_are_literal_in_the_new_branches(client, auth_headers, db_session):
    _parent, bom = _assembly(db_session, "ACME-900")
    lines = {}
    for find in ("%_", "29\\", "29-1", "A-1", "29X"):
        child = add_part(db_session, f"ACME-LIT-{len(lines)}")
        add_line(db_session, bom, child, find)
        lines[find] = child
    literal_doc = add_doc(db_session, "DOC-%_", "Literal %_ spec")
    add_doc(db_session, "DOC-AB", "Other spec")
    db_session.commit()

    assert [hit["id"] for hit in body(client, auth_headers, "%_", types="bom_line")["results"]] == [lines["%_"].id]
    assert [hit["id"] for hit in body(client, auth_headers, "29\\", types="bom_line")["results"]] == [lines["29\\"].id]
    assert [hit["id"] for hit in body(client, auth_headers, "%_", types="document")["results"]] == [literal_doc.id]
    assert body(client, auth_headers, "DOC-%", types="document")["total"] == 1


# --------------------------------------------------------------------------- 17 Postgres SQL shape


def _documents_param_values(compiled) -> List[Iterable[str]]:
    return [value for value in compiled.params.values() if isinstance(value, (list, tuple))]


def test_the_union_compiles_for_postgres_with_every_join_tenant_scoped(db_session):
    user = make_user(db_session, role=UserRole.MANAGER)
    user.export_authorized = True
    db_session.commit()
    compiled = _search_statement(1, user, "ACME-100 29-2").select().compile(dialect=postgresql.dialect())
    sql = str(compiled)
    for needle in (
        "bom_items.company_id",
        "boms.company_id",
        "search_bom_parent.company_id",
        "search_bom_child.company_id",
        "documents.access_level IN",
        "parts.drawing_number",
    ):
        assert needle in sql, needle
    assert any(EXPORT in values for values in _documents_param_values(compiled))

    bound = _search_statement(1, user, "ACME-100 29-2", model_bound=True).select().compile(dialect=postgresql.dialect())
    assert "documents.access_level IN" in str(bound)
    level_lists = _documents_param_values(bound)
    assert level_lists, "the model-bound branch must still carry an access-level list"
    assert all(EXPORT not in values for values in level_lists)
    assert any(RESTRICTED in values for values in level_lists)
