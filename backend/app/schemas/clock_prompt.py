"""Clock prompts (Labor AI spec 5.1 / 5.2): the floor's reminders about the caller's own open clocks.

``ClockPrompt`` rides ``GET /shop-floor/my-active-job`` as ``clock_prompts`` (built by
``services/clock_prompt_service.py``, emitted through ``model_dump(mode="json")`` so every
datetime leaves as UTC ``Z``). ``ClockPromptAnswer`` / ``ClockPromptAnswerResponse`` are the
body and response of ``POST /shop-floor/clock-prompts/{time_entry_id}/answer`` -- the operator's
own "still working" / "I already stopped". The answer never carries a time: an operator cannot
backdate a clock-out through it.
"""

from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict

from app.schemas.base import UTCModel

ClockPromptKind = Literal[
    "open_on_closed_work",
    "superseded_same_machine",
    "past_shift_end",
    "longer_than_usual",
    "not_clocked_in",
]
ClockPromptSeverity = Literal["warning", "info"]
# The roster's closed vocabulary (no text): open_on_closed_work cannot occur on a queued or
# held operation's roster, and not_clocked_in is about the caller, never a roster row.
RosterPromptKind = Literal["past_shift_end", "longer_than_usual", "superseded_same_machine"]
ClockPromptAnswerKind = Literal["still_working", "stopped"]


class ClockPromptSupersededBy(UTCModel):
    """The later clock-in at the same single-job work center that ended this one."""

    time_entry_id: int
    operation_name: Optional[str] = None
    clock_in: datetime


class ClockPrompt(UTCModel):
    """One reminder about one of the caller's own clocks (or, for not_clocked_in, about none)."""

    kind: ClockPromptKind
    severity: ClockPromptSeverity
    time_entry_id: Optional[int] = None
    operation_id: Optional[int] = None
    clock_in: Optional[datetime] = None
    work_order_number: Optional[str] = None
    unit_number: Optional[str] = None
    operation_number: Optional[str] = None
    operation_name: Optional[str] = None
    work_center_id: Optional[int] = None
    work_center_name: Optional[str] = None
    elapsed_minutes: Optional[int] = None
    shift_end: Optional[datetime] = None
    expected_minutes: Optional[int] = None
    superseded_by: Optional[ClockPromptSupersededBy] = None
    stale: bool = False
    still_working_confirmed_at: Optional[datetime] = None
    operator_stopped_confirmed_at: Optional[datetime] = None
    auto_close_at: Optional[datetime] = None
    can_answer: bool = False


class ClockPromptAnswer(BaseModel):
    """The operator's answer. No time field, by design."""

    model_config = ConfigDict(extra="forbid")

    answer: ClockPromptAnswerKind


class ClockPromptAnswerResponse(UTCModel):
    time_entry_id: int
    answer: ClockPromptAnswerKind
    answered_at: datetime
    # When a still-working answer's hold ends and the prompts may return; None for "stopped".
    prompts_resume_at: Optional[datetime] = None
