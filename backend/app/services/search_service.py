"""Tenant-scoped entity search with database ranking and complete, paged counts."""

from typing import Any, List, Optional, Sequence, Tuple

from fastapi import HTTPException
from pydantic import BaseModel
from sqlalchemy import Integer, String, and_, case, cast, func, literal, or_, select, union_all
from sqlalchemy.orm import Session, aliased

from app.core.credentials import is_read_only_api_token
from app.models.bom import BOM, BOMItem
from app.models.customer import Customer
from app.models.document import Document
from app.models.part import Part
from app.models.part_number_alias import PartNumberAlias, normalize_alias_key
from app.models.purchasing import PurchaseOrder, Vendor
from app.models.quote import Quote
from app.models.routing import Routing
from app.models.user import User, UserRole
from app.models.work_order import WorkOrder
from app.services.document_access import model_visible_documents_clause, visible_documents_clause

SEARCH_TYPES = (
    "part",
    "work_order",
    "customer",
    "bom",
    "bom_line",
    "routing",
    "user",
    "vendor",
    "purchase_order",
    "quote",
    "document",
)
LINKS = {
    "part": ("/parts/{}", "cube"),
    "work_order": ("/work-orders/{}", "clipboard"),
    "customer": ("/customers?id={}", "building"),
    "bom": ("/bom?id={}", "document"),
    # A BOM-line hit opens the CHILD part -- the part the find number names -- never the parent.
    "bom_line": ("/parts/{}", "list"),
    "routing": ("/routing?id={}", "list"),
    "user": ("/users?id={}", "user"),
    "vendor": ("/purchasing?vendor={}", "truck"),
    "purchase_order": ("/purchasing?po={}", "document"),
    "quote": ("/quotes?id={}", "currency"),
    "document": ("/documents?document={}", "document"),
}


class SearchResult(BaseModel):
    id: int
    type: str
    title: str
    subtitle: Optional[str] = None
    url: str
    icon: str
    matched_alias: Optional[str] = None

    class Config:
        from_attributes = True


class SearchResponse(BaseModel):
    query: str
    total: int
    results: List[SearchResult]
    categories: dict
    offset: int = 0
    limit: int = 20
    has_more: bool = False


def _work_order_subtitle(work_order) -> str:
    base = f"{work_order.customer_name or ''} - {work_order.status.value}".strip(" -")
    unit = (work_order.unit_number or "").strip()
    return f"{base} - Unit {unit}".strip(" -") if unit else base


def _escape_like(text: str) -> str:
    """Escape LIKE wildcards and the backslash escape character itself."""
    return text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _search_statement(company_id: int, current_user: User, q: str, model_bound: bool = False):
    """Build one UNION before ordering/limiting; exact hits cannot be lost to a branch cap.

    Every visibility rule sits INSIDE its branch's WHERE, never after the union: ``categories``,
    ``total`` and ``has_more`` are computed over the union, so a row filtered later would still
    be counted -- a hidden record would leak as a number. ``model_bound=True`` (Copilot/Hank,
    whose results go to an AI model) narrows the document branch to what may leave for a model.
    """
    needle = q.lower()
    escaped = _escape_like(needle)
    contains = f"%{escaped}%"
    prefix = f"{escaped}%"
    statements = []

    def add(
        kind,
        model,
        title,
        subtitle,
        fields,
        conditions=(),
        join_part=False,
        alias=None,
        near=None,
        match=None,
        exact=None,
        row_id=None,
        sort_id=None,
        joins: Sequence[Tuple[Any, Any]] = (),
    ):
        """One union branch over ``model``.

        Rank 0 = ``exact`` (default: any field equals the query), 1 = ``near`` (a retired alias,
        or a branch's own second tier), 2 = a title prefix, 3 = anything else. ``match`` replaces
        the default contains-LIKE over ``fields`` (plus the alias hit) as the branch's match
        predicate. ``row_id`` is the id the result links to (default ``model.id``); ``sort_id`` is
        the final tie-break (default ``model.id``), so two rows sharing a ``row_id`` still page
        deterministically. ``joins`` are ``(target, onclause)`` pairs for a multi-table branch --
        the caller must put ``company_id`` on EVERY joined table in ``conditions``; this helper
        scopes only ``model``.
        """
        if exact is None:
            exact = or_(*(func.lower(field) == needle for field in fields))
        # A current identifier wins over its retired alias; both beat broad matches.
        ranks = [(exact, 0)]
        if near is not None:
            ranks.append((near, 1))
        ranks.append((func.lower(title).like(prefix, escape="\\"), 2))
        if match is None:
            matches = [func.lower(field).like(contains, escape="\\") for field in fields]
            if alias is not None:
                matches.append(alias.is_not(None))
            match = or_(*matches)
        stmt = select(
            (model.id if row_id is None else row_id).label("id"),
            literal(kind).label("type"),
            title.label("title"),
            cast(subtitle, String).label("subtitle"),
            case(*ranks, else_=3).label("rank"),
            (alias if alias is not None else cast(literal(None), String)).label("matched_alias"),
            cast(model.id if sort_id is None else sort_id, Integer).label("sort_id"),
        ).select_from(model)
        if join_part:
            stmt = stmt.join(Part, model.part_id == Part.id)
        for target, onclause in joins:
            stmt = stmt.join(target, onclause)
        stmt = stmt.where(model.company_id == company_id, *conditions, match)
        statements.append(stmt)

    aliases = (
        select(PartNumberAlias.alias_number)
        .where(
            PartNumberAlias.company_id == company_id,
            PartNumberAlias.part_id == Part.id,
            func.lower(PartNumberAlias.alias_number_key).like(contains, escape="\\"),
        )
        .order_by(
            case((PartNumberAlias.alias_number_key == normalize_alias_key(q), 0), else_=1),
            PartNumberAlias.alias_number_key,
            PartNumberAlias.id,
        )
        .limit(1)
        .correlate(Part)
        .scalar_subquery()
    )
    exact_alias = (
        select(PartNumberAlias.id)
        .where(
            PartNumberAlias.company_id == company_id,
            PartNumberAlias.part_id == Part.id,
            PartNumberAlias.alias_number_key == normalize_alias_key(q),
        )
        .correlate(Part)
        .exists()
    )
    # A hit on the drawing number says so; any other hit keeps the plain name subtitle.
    part_subtitle = case(
        (
            func.lower(Part.drawing_number).like(contains, escape="\\"),
            func.coalesce(Part.name, "") + " · Dwg " + func.coalesce(Part.drawing_number, ""),
        ),
        else_=Part.name,
    )
    add(
        "part",
        Part,
        Part.part_number,
        part_subtitle,
        [Part.part_number, Part.name, Part.description, Part.customer_part_number, Part.drawing_number],
        [Part.is_active.is_(True), Part.is_deleted.is_(False)],
        alias=aliases,
        near=exact_alias,
    )
    wo_subtitle = func.trim(func.coalesce(WorkOrder.customer_name, "") + " - " + cast(WorkOrder.status, String), " -")
    wo_subtitle = wo_subtitle + case(
        (
            func.length(func.trim(func.coalesce(WorkOrder.unit_number, ""))) > 0,
            literal(" - Unit ") + func.trim(WorkOrder.unit_number),
        ),
        else_="",
    )
    add(
        "work_order",
        WorkOrder,
        WorkOrder.work_order_number,
        wo_subtitle,
        [
            WorkOrder.work_order_number,
            WorkOrder.customer_po,
            WorkOrder.lot_number,
            WorkOrder.unit_number,
            WorkOrder.customer_name,
        ],
        [WorkOrder.is_deleted.is_(False)],
    )
    add(
        "customer",
        Customer,
        Customer.name,
        Customer.code,
        [Customer.name, Customer.code, Customer.email],
        [Customer.is_active.is_(True), Customer.is_deleted.is_(False)],
    )
    for kind, model in (("bom", BOM), ("routing", Routing)):
        add(
            kind,
            model,
            Part.part_number,
            func.coalesce(Part.name, "") + " - Rev " + func.coalesce(model.revision, ""),
            [Part.part_number, Part.name, model.description],
            [
                model.is_active.is_(True),
                model.is_deleted.is_(False),
                Part.company_id == company_id,
                Part.is_deleted.is_(False),
            ],
            join_part=True,
        )
    # People are an Admin/Manager search. A READ-ONLY API token never gets them, whatever
    # its user's role: the Users tag is denied to read-only tokens
    # (WERCO_MCP_READ_ONLY_DENY_TAGS), and this is the one read that would hand an agent
    # names, emails and employee ids anyway.
    if current_user.role in (UserRole.ADMIN, UserRole.MANAGER) and not is_read_only_api_token(current_user):
        add(
            "user",
            User,
            func.trim(func.coalesce(User.first_name, "") + " " + func.coalesce(User.last_name, "")),
            User.email,
            [User.first_name, User.last_name, User.email, User.employee_id],
            [User.is_active.is_(True)],
        )
    add(
        "vendor",
        Vendor,
        Vendor.name,
        Vendor.code,
        [Vendor.name, Vendor.code],
        [Vendor.is_active.is_(True), Vendor.is_deleted.is_(False)],
    )
    add(
        "purchase_order",
        PurchaseOrder,
        PurchaseOrder.po_number,
        PurchaseOrder.status,
        [PurchaseOrder.po_number],
        [PurchaseOrder.is_deleted.is_(False)],
    )
    add("quote", Quote, Quote.quote_number, Quote.customer_name, [Quote.quote_number, Quote.customer_name])
    _add_bom_line_branch(add, company_id, q, needle, escaped)
    # Documents: the access-level rule is a branch condition, so a document the caller cannot
    # open is indistinguishable from one that does not exist -- absent from results AND from
    # every count. A READ-ONLY API token gets no document branch at all: the Documents tag is
    # in READ_ONLY_DENY_TAG_FLOOR, and this read must not hand it what GET /documents refuses.
    if not is_read_only_api_token(current_user):
        visible = (
            model_visible_documents_clause(current_user, company_id)
            if model_bound
            else visible_documents_clause(current_user, company_id)
        )
        number = func.lower(Document.document_number)
        add(
            "document",
            Document,
            Document.document_number,
            func.coalesce(Document.title, "")
            + " · Rev "
            + func.coalesce(Document.revision, "")
            + " · "
            + func.coalesce(Document.status, ""),
            [Document.document_number, Document.title],
            [visible],
            exact=or_(number == needle, number.like(prefix, escape="\\"), func.lower(Document.title) == needle),
        )
    return union_all(*statements).subquery("search_matches")


def _find_number_predicates(find: str, find_escaped: str):
    """(exact, splice child) predicates for one find number; ``find`` is already lower-cased."""
    exact = func.lower(BOMItem.find_number) == find
    splice = or_(
        func.lower(BOMItem.find_number).like(f"{find_escaped}-%", escape="\\"),
        func.lower(BOMItem.splice_group) == find,
    )
    return exact, splice


def _add_bom_line_branch(add, company_id: int, q: str, needle: str, escaped: str) -> None:
    """``bom_line``: a BOM item found by its find number ("29-2"), never by a contains-LIKE.

    "29" finds line 29 (rank 0) and its splice pieces 29-1.. (rank 1, ahead of parts whose
    number merely starts with 29) but never 290 or 129. "ACME-100 29-2" -- parent part number,
    a space, then a find number -- finds that one line. The hit links to the CHILD part.
    """
    parent = aliased(Part, name="search_bom_parent")
    child = aliased(Part, name="search_bom_child")
    exact, splice = _find_number_predicates(needle, escaped)
    if any(ch.isspace() for ch in q):
        parent_number, find = q.rsplit(None, 1)
        find_lower = find.lower()
        find_escaped = _escape_like(find_lower)
        scoped_exact, scoped_splice = _find_number_predicates(find_lower, find_escaped)
        of_parent = func.lower(parent.part_number) == parent_number.strip().lower()
        exact = or_(exact, and_(of_parent, scoped_exact))
        splice = or_(splice, and_(of_parent, scoped_splice))
    find_label = func.coalesce(BOMItem.find_number, cast(BOMItem.item_number, String), "")
    add(
        "bom_line",
        BOMItem,
        child.part_number,
        literal("Find #")
        + find_label
        + " in "
        + func.coalesce(parent.part_number, "")
        + " Rev "
        + func.coalesce(parent.revision, ""),
        [],
        [
            # add() scopes bom_items; every joined table carries its own company predicate.
            BOM.company_id == company_id,
            parent.company_id == company_id,
            child.company_id == company_id,
            BOM.is_active.is_(True),
            BOM.is_deleted.is_(False),
            # Parent is filtered on is_deleted only, like the bom/routing branches: the BOM's own
            # is_active is the "this structure is in use" switch, and the hit opens the child.
            parent.is_deleted.is_(False),
            child.is_deleted.is_(False),
            child.is_active.is_(True),
        ],
        match=or_(exact, splice),
        exact=exact,
        near=splice,
        row_id=child.id,
        sort_id=BOMItem.id,
        joins=[
            (BOM, BOMItem.bom_id == BOM.id),
            (parent, BOM.part_id == parent.id),
            (child, BOMItem.component_part_id == child.id),
        ],
    )


def run_global_search(
    *,
    db: Session,
    company_id: int,
    current_user: User,
    q: str,
    limit: int = 20,
    types: Optional[str] = None,
    offset: int = 0,
    model_bound: bool = False,
) -> SearchResponse:
    selected = ({item.strip().lower() for item in types.split(",") if item.strip()} or None) if types else None
    if selected and not selected.issubset(SEARCH_TYPES):
        raise HTTPException(status_code=422, detail="Unknown search type")
    q = q.strip()
    if not q:
        return SearchResponse(query=q, total=0, categories={}, results=[], offset=offset, limit=limit)
    matches = _search_statement(company_id, current_user, q, model_bound=model_bound)
    categories = dict(db.execute(select(matches.c.type, func.count()).group_by(matches.c.type)).all())
    if selected is not None:
        # Callers such as Copilot explicitly exclude people. Their response
        # must not disclose even a count for an excluded record type.
        categories = {kind: count for kind, count in categories.items() if kind in selected}
    total = sum(count for kind, count in categories.items() if selected is None or kind in selected)
    stmt = select(matches)
    if selected:
        stmt = stmt.where(matches.c.type.in_(sorted(selected)))
    stmt = stmt.order_by(matches.c.rank, func.lower(matches.c.title), matches.c.type, matches.c.id, matches.c.sort_id)
    rows = db.execute(stmt.offset(offset).limit(limit)).mappings().all()
    results = [
        SearchResult(
            id=row["id"],
            type=row["type"],
            title=row["title"],
            subtitle=row["subtitle"],
            matched_alias=row["matched_alias"],
            url=LINKS[row["type"]][0].format(row["id"]),
            icon=LINKS[row["type"]][1],
        )
        for row in rows
    ]
    return SearchResponse(
        query=q,
        total=total,
        categories=categories,
        results=results,
        offset=offset,
        limit=limit,
        has_more=offset + len(results) < total,
    )
