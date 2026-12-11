from datetime import datetime
from typing import List, Literal, Optional

from app.schemas.base import UTCModel

PartHistoryCategory = Literal["part", "revision", "bom", "routing", "document", "change_log"]


class PartHistoryEntry(UTCModel):
    """One audited change on a part, its BOM, its routings or its documents, or one change-log event
    (``evidence="business_record"``, category ``change_log``) on an entry naming the part.

    ``detail`` names the CHANGED FIELDS only ("Updated name, revision") from a reviewed list;
    no value, reason, note, cost, record number or email is ever returned.
    """

    id: str
    occurred_at: datetime
    category: PartHistoryCategory
    evidence: Literal["audit", "business_record"]
    title: str
    detail: Optional[str] = None
    actor_id: Optional[int] = None
    actor_name: Optional[str] = None
    source_label: str
    source_url: str


class PartHistoryResponse(UTCModel):
    items: List[PartHistoryEntry]
    next_cursor: Optional[str] = None
    coverage: str = (
        "Audit history of this part, its revisions, BOM and BOM lines, routings and documents, plus "
        "change-log events on entries that name it. "
        "Field names only: values, reasons and notes are not shown. Routing header edits, routing "
        "deletions and step reorders are not audited and do not appear; documents you cannot open are left out."
    )
