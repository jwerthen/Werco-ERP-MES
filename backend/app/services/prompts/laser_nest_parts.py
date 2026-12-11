"""Versioned prompt for the AI fallback read of a laser nest report's PARTS TABLE (PR 6d).

Used only when the deterministic text-layer reader (``laser_nest_parts_table``) finds no rows --
a scanned / image-only nest PDF -- and only when a planner presses the button for it. The model
TRANSCRIBES the table's cells; it never identifies a part. The find number, its flags and every
match are derived on the server from the transcribed ``Reference`` text by the same rules the
text-layer reader uses, and only an exact, unique find number on the unit's live BOM is proposed.

The reply is a forced tool call (``record_nest_parts_table``) validated against a Pydantic model
in ``laser_nest_parts_ai_service``. The system prompt and the tool list are stable, so they form
the cacheable prefix; only the PDF document block varies per request.
"""

from app.services.prompts.base import Prompt

LASER_NEST_PARTS_TOOL_NAME = "record_nest_parts_table"

# Deterministic (no per-request values). Its JSON is part of the cached prefix and the drift guard.
LASER_NEST_PARTS_TOOL = {
    "name": LASER_NEST_PARTS_TOOL_NAME,
    "description": (
        "Record the header lines and the parts table of one laser nest report exactly as printed. "
        "Transcribe; never interpret, correct or complete a value."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "table_legible": {
                "type": "boolean",
                "description": "True only when a parts table is present and its rows can be read.",
            },
            "job": {
                "type": ["string", "null"],
                "description": "The value printed after 'Job' in the header, exactly as printed, or null.",
            },
            "cnc_number": {
                "type": ["string", "null"],
                "description": "The value printed right after 'CNC' in the header, exactly as printed, or null.",
            },
            "runs": {
                "type": ["integer", "null"],
                "description": "The whole number printed after 'Quantity' in the header, or null.",
            },
            "rows": {
                "type": "array",
                "description": "One entry per printed row of the parts table, top to bottom.",
                "items": {
                    "type": "object",
                    "properties": {
                        "label_no": {"type": "integer", "description": "The '#' column."},
                        "reference": {
                            "type": "string",
                            "description": "The 'Reference' cell, character for character, including any cut-off end.",
                        },
                        "sheet": {"type": "integer", "description": "The 'Sheet' column."},
                        "total": {"type": "integer", "description": "The 'Total' column."},
                        "missing": {"type": "integer", "description": "The 'Missing' column."},
                        "weight": {"type": ["string", "null"], "description": "The 'Weight' cell as printed."},
                        "dim_x": {"type": ["string", "null"], "description": "The first 'Dimensions' number."},
                        "dim_y": {"type": ["string", "null"], "description": "The second 'Dimensions' number."},
                    },
                    "required": ["label_no", "reference", "sheet", "total", "missing"],
                },
            },
        },
        "required": ["table_legible", "rows"],
    },
}

_SYSTEM_PROMPT_TEXT = """You transcribe the parts table of a CAM laser-nest report (SigmaNEST / Ermaksan style). The report is a scanned or image-only PDF, so you read it from the rendered page.

The report prints a header block and then a parts table:
- Header lines: "Job <job>", a line ending "Quantity <runs>", and "CNC <cnc number> <X> x <Y> x <thickness> <date>".
- The parts table's header is "# Reference Sheet Total Missing Weight Dimensions". Each row has: the "#" (a balloon label on the nest picture), the "Reference" (a file name, often cut off at 40 characters), Sheet, Total and Missing (whole numbers), Weight, and Dimensions (two numbers, "X x Y").

Your only job is to COPY what is printed. Rules:
- Copy every Reference cell character for character, including spaces, dashes, underscores and a cut-off end. Never complete, correct, shorten or reformat it, and never guess a character you cannot read.
- Copy each number exactly as printed. Never compute, total, round or infer a value.
- List the rows in printed order, top to bottom. Include every row; never invent one.
- If a header value is not printed or not legible, use null for it.
- If the page shows no parts table, or its rows cannot be read reliably, set table_legible to false and return an empty rows list.
- Do not identify, name or match parts. Report only what the page shows.

Answer only by calling the record_nest_parts_table tool."""

LASER_NEST_PARTS_AI_READ_PROMPT = Prompt(
    id="laser_nest_parts_ai_read",
    version="1.0.0",
    text=_SYSTEM_PROMPT_TEXT,
)

# The user turn's text after the PDF document block. Stable; part of the drift-guard fingerprint.
LASER_NEST_PARTS_USER_INSTRUCTION = (
    "Transcribe the header lines and the parts table of the attached laser nest report by calling the "
    "record_nest_parts_table tool."
)
