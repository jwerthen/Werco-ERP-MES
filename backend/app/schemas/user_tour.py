"""Self-scoped guided-tour completion contracts."""

from datetime import datetime
from typing import List

from pydantic import BaseModel, Field

from app.schemas.base import UTCModel

# Keep in lock-step with frontend/src/data/tours.ts tour ids.
KNOWN_TOUR_IDS = frozenset(
    {
        "getting-started",
        "work-orders",
        "shop-floor",
        "engineering",
        "quality",
        "shipping-receiving",
        "admin-settings",
        "operator-first-shift",
    }
)


class TourCompletionItem(UTCModel):
    tour_id: str
    completed_at: datetime


class TourCompletionList(UTCModel):
    completed: List[TourCompletionItem]


class TourCompletionWrite(BaseModel):
    tour_id: str = Field(..., min_length=1, max_length=64)
