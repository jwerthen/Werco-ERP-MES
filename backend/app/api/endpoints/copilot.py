"""Hank chat endpoint — tenant ERP lookups and employee-reviewed proposals.

POST /api/v1/copilot/chat

- Any authenticated user (individual tools mirror their source endpoints'
  access rules; see ``app/services/copilot_service.py``).
- Conversation state is client-held: the request carries the full history and
  the server is stateless between turns.
- Default response is a Server-Sent-Events stream (``text/event-stream``) of
  JSON frames: ``tool_use`` activity hints, ``delta`` answer chunks, then one
  ``final`` frame matching :class:`CopilotChatResponse`. Pass ``?stream=false``
  for a plain JSON response.
- Per-user rate limit (default 20 requests/minute, ``COPILOT_RATE_LIMIT_PER_MINUTE``)
  on top of the app-wide slowapi per-IP limits configured in ``app/main.py``.
  The budget is shared across processes through Redis when ``REDIS_URL`` is set.
"""

import json
import logging
import os
from typing import Generator

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.api.deps import get_current_company_id, get_current_user
from app.core.rate_limiter import check_rate_limit, reset_rate_limiter_for_tests
from app.db.database import get_db
from app.models.user import User
from app.schemas.copilot import CopilotChatRequest, CopilotChatResponse
from app.services.copilot_service import CopilotService
from app.services.llm_client import LLMEgressDisabledError, LLMNotConfiguredError

logger = logging.getLogger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Per-user rate limit (Redis sliding window, in-process fallback).
# The global slowapi middleware in app/main.py is keyed by client IP; copilot
# turns are expensive (multi-call LLM loops), so we add a per-user budget here.
# The budget is shared across processes/replicas through Redis.
# ---------------------------------------------------------------------------
COPILOT_RATE_LIMIT_PER_MINUTE = int(os.getenv("COPILOT_RATE_LIMIT_PER_MINUTE", "20"))
_RATE_WINDOW_SECONDS = 60.0


def _copilot_rate_key(user_id: int) -> str:
    return f"copilot:user:{int(user_id)}"


def reset_copilot_rate_limit() -> None:
    """Clear the in-process fallback. Tests call this between cases."""
    reset_rate_limiter_for_tests()


def _check_rate_limit(user_id: int) -> None:
    if not check_rate_limit(
        _copilot_rate_key(user_id),
        limit=COPILOT_RATE_LIMIT_PER_MINUTE,
        window_seconds=_RATE_WINDOW_SECONDS,
    ):
        raise HTTPException(status_code=429, detail="Hank rate limit exceeded; try again in a minute.")


def _sse_frame(payload: dict) -> str:
    return f"data: {json.dumps(payload, default=str)}\n\n"


@router.post("/chat", response_model=None)
def copilot_chat(
    request: CopilotChatRequest,
    stream: bool = Query(
        default=True,
        description="Stream the answer as Server-Sent Events (default). Set false for a plain JSON response.",
    ),
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user),
    company_id: int = Depends(get_current_company_id),
):
    """Ask Hank a question about your company's ERP data.

    The copilot answers via tool calls against existing read endpoints (work
    orders, blockers, schedule load/conflicts, inventory, customers, documents,
    search) and can save a private task proposal for explicit employee review.
    Business actions execute only through typed Hank task commands. The panel's
    PDF upload uses the separate, role-gated document upload endpoint.

    Streaming frames (``data: <json>``):
    - ``{"type": "tool_use", "tool": ..., "summary": ...}`` — a lookup ran
    - ``{"type": "delta", "text": ...}`` — answer text chunk
    - ``{"type": "final", ...}`` — full :class:`CopilotChatResponse` payload
    - ``{"type": "error", "message": ...}`` — terminal error frame
    """
    if request.messages[-1].role != "user":
        raise HTTPException(status_code=422, detail="The last message must be from the user.")

    # Consume a rate-limit token only AFTER request validation, so malformed
    # requests don't burn the caller's per-minute budget.
    _check_rate_limit(current_user.id)

    service = CopilotService(db, company_id=company_id, user=current_user)
    service.attach_documents(request.intake_file_ids)
    plain_messages = [{"role": m.role, "content": m.content} for m in request.messages]

    if not stream:
        try:
            final = service.run_chat(messages=plain_messages, context_hint=request.context_hint)
        except LLMNotConfiguredError:
            raise HTTPException(status_code=503, detail="Hank is not configured on this server.")
        except LLMEgressDisabledError:
            raise HTTPException(status_code=403, detail="AI features are disabled for your company.")
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        except Exception as exc:
            logger.exception("Copilot chat failed")
            raise HTTPException(status_code=502, detail=f"AI service error: {type(exc).__name__}")
        db.commit()
        return CopilotChatResponse(**final)

    def event_stream() -> Generator[str, None, None]:
        try:
            final_event = None
            for event in service.stream_chat(messages=plain_messages, context_hint=request.context_hint):
                if event.get('type') == 'final':
                    final_event = event
                else:
                    yield _sse_frame(event)
            # A saved proposal link is a receipt: publish it only after commit.
            db.commit()
            if final_event is not None:
                yield _sse_frame(final_event)
        except LLMNotConfiguredError:
            yield _sse_frame({"type": "error", "message": "Hank is not configured on this server."})
        except LLMEgressDisabledError:
            yield _sse_frame({"type": "error", "message": "AI features are disabled for your company."})
        except ValueError as exc:
            yield _sse_frame({"type": "error", "message": str(exc)})
        except Exception as exc:
            db.rollback()
            logger.exception("Copilot chat stream failed")
            yield _sse_frame({"type": "error", "message": f"AI service error: {type(exc).__name__}"})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
