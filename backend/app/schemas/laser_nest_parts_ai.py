"""Request / response shapes for the AI fallback read of a nest PDF's parts table (PR 6d, no migration).

Two explicit POSTs, one per screen, both pure reads apart from the AI call's usage telemetry:

* ``POST /laser-nests/parts/ai-read`` -- the nest import review. Multipart: the package the
  planner is importing (the same file the preview read) plus the row's ``source_file`` (and
  ``source_pages`` for a bare PDF). Form fields, so this module carries only the response.
* ``POST /laser-nests/{laser_nest_id}/parts/ai-read`` -- the backfill screen, for a stored nest PDF
  with no text layer (:class:`LaserNestPartsAiReadRequest`).

Each answers the transcribed table pushed through the 6a matcher (:class:`LaserNestPartsAiReadResponse`)
and an ``ai_read_token`` that the import commit (``rows[].ai_read_token``) or the backfill commit
(``nests[].ai_read_token``) accepts. Rows saved from it are always proposals (``match_source`` ``ai``).
"""

from typing import List, Optional

from pydantic import BaseModel, Field

from app.schemas.base import UTCModel
from app.schemas.laser_nest_part import MAX_UNITS, NestPartsTablePreview


class LaserNestPartsAiReadRequest(BaseModel):
    """The unit to match against (else the job prefix) and the unit count (blank skips the check)."""

    unit_part_id: Optional[int] = Field(None, gt=0, description="The unit to match against (else the job prefix).")
    units: Optional[int] = Field(None, ge=1, le=MAX_UNITS, description="Units in the job; blank skips the check.")


class LaserNestPartsAiReadResponse(UTCModel):
    """What the AI transcribed, matched by the server. Advisory; nothing was written."""

    read_by: str = Field("ai", description="Always 'ai': these rows were transcribed by AI from the PDF image.")
    laser_nest_id: Optional[int] = Field(None, description="The nest read (backfill screen only).")
    document_id: Optional[int] = Field(None, description="The stored PDF read (backfill screen only).")
    source_file: Optional[str] = Field(None, description="The package row read (import review only).")
    parts_table: NestPartsTablePreview
    quantity_warnings: List[str] = Field(default_factory=list)
    ai_read_token: Optional[str] = Field(
        None,
        description=(
            "Send back on the import or backfill commit to save these rows as proposals. Null when no rows were "
            "read. Bound to you, this company and this exact PDF; expires after two hours."
        ),
    )
    model: str = Field(..., description="The model that read the PDF.")
    prompt_version: str = Field(..., description="The prompt version (laser_nest_parts_ai_read).")
