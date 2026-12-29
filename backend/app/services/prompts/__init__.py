"""Versioned prompt registry for all Anthropic-powered features.

Every prompt that reaches the API has an entry here so that:
- AIUsageEvent rows record which prompt version produced a given call, and
- AIInteractionEvent / AIRecommendation rows can attribute learning signals
  to the prompt revision that generated the suggestion.

Bump the ``version`` (semver) whenever prompt text or request layout changes,
record the change in ``CHANGELOG.md`` in this package, and APPEND the new
``{version, sha256, variants}`` entry to ``prompt_lock.json`` (never edit an
existing entry). ``tests/test_prompt_drift_guard.py`` renders every builder and
fails until all three agree. Prompt text should be stable, deterministic content
(no timestamps, no per-request values) — it forms the cacheable prefix for prompt
caching.

Retired ids stay reserved and are never reused, because historical
``ai_usage_events`` / ``ai_interaction_events`` rows reference them:

- ``auto_execute_decision`` (retired 2026-11-05, owner ruling 3 -- see CHANGELOG.md);
- ``estimate_drawing_extraction`` (retired 2026-09-16 with the legacy Estimate
  Workbench -- see CHANGELOG.md).
"""

from typing import Dict

from app.services.prompts.base import Prompt
from app.services.prompts.copilot import COPILOT_CHAT_PROMPT, NL_SEARCH_INTENT_PROMPT
from app.services.prompts.extraction import (
    BOM_EXTRACTION_PROMPT,
    BOM_EXTRACTION_SCHEMA,
    PO_EXTRACTION_PROMPT,
    PO_EXTRACTION_SCHEMA,
)
from app.services.prompts.fabrication_quote_drawing import FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT
from app.services.prompts.hank_intake import HANK_INTAKE_PROMPT
from app.services.prompts.laser_nest import (
    LASER_NEST_EXTRACTION_PROMPT,
    LASER_NEST_EXTRACTION_SCHEMA,
    LASER_NEST_SEGMENTATION_PROMPT,
    LASER_NEST_VERIFICATION_PROMPT,
)
from app.services.prompts.laser_nest_parts import LASER_NEST_PARTS_AI_READ_PROMPT
from app.services.prompts.qms import QMS_CLAUSE_EXTRACTION_PROMPT, QMS_CLAUSE_EXTRACTION_TEMPLATE, QMS_CLAUSE_SCHEMA
from app.services.prompts.routing import ROUTING_GENERATION_PROMPT
from app.services.prompts.sheet_stock import SHEET_STOCK_DISAMBIGUATION_PROMPT

PROMPT_REGISTRY: Dict[str, Prompt] = {
    prompt.id: prompt
    for prompt in (
        PO_EXTRACTION_PROMPT,
        BOM_EXTRACTION_PROMPT,
        LASER_NEST_EXTRACTION_PROMPT,
        LASER_NEST_SEGMENTATION_PROMPT,
        LASER_NEST_VERIFICATION_PROMPT,
        LASER_NEST_PARTS_AI_READ_PROMPT,
        SHEET_STOCK_DISAMBIGUATION_PROMPT,
        ROUTING_GENERATION_PROMPT,
        QMS_CLAUSE_EXTRACTION_PROMPT,
        COPILOT_CHAT_PROMPT,
        NL_SEARCH_INTENT_PROMPT,
        HANK_INTAKE_PROMPT,
        FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT,
    )
}

__all__ = [
    "Prompt",
    "PROMPT_REGISTRY",
    "PO_EXTRACTION_PROMPT",
    "PO_EXTRACTION_SCHEMA",
    "BOM_EXTRACTION_PROMPT",
    "BOM_EXTRACTION_SCHEMA",
    "LASER_NEST_EXTRACTION_PROMPT",
    "LASER_NEST_EXTRACTION_SCHEMA",
    "LASER_NEST_SEGMENTATION_PROMPT",
    "LASER_NEST_VERIFICATION_PROMPT",
    "LASER_NEST_PARTS_AI_READ_PROMPT",
    "SHEET_STOCK_DISAMBIGUATION_PROMPT",
    "ROUTING_GENERATION_PROMPT",
    "QMS_CLAUSE_EXTRACTION_PROMPT",
    "QMS_CLAUSE_EXTRACTION_TEMPLATE",
    "QMS_CLAUSE_SCHEMA",
    "COPILOT_CHAT_PROMPT",
    "NL_SEARCH_INTENT_PROMPT",
    "HANK_INTAKE_PROMPT",
    "FABRICATION_QUOTE_DRAWING_EXTRACT_PROMPT",
]
