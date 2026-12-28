"""Deterministic RFQ intake triage (L0-L3), compliance gate detection,
auto-draft plan construction, exception-first review queue, and customer
clarification drafting.

Pure domain logic: zero ORM, HTTP, or external AI dependencies.
No material, rate, bend allowance, or BOM quantity is ever marked reviewed
automatically — every generated item enters the QuotePlan with
``reviewed=False`` and an explicit file/SHA-256 provenance anchor.
"""

from __future__ import annotations

import re
from decimal import Decimal
from pathlib import PurePosixPath
from typing import Any, Literal

from .schemas import (
    Assumption,
    BomEdge,
    BrakeRecipe,
    Evidence,
    LaserCutClass,
    LaserRecipe,
    OperationLine,
    PartDefinition,
    QuotePlan,
    RootDemand,
)

TRIAGE_VERSION = "intake-triage-1.0.0"

TriageLevel = Literal["L0", "L1", "L2", "L3"]

# Layer name tokens that represent non-cutting geometry in fabrication DXFs.
NON_CUT_LAYER_TOKENS = (
    "dim",
    "dimension",
    "text",
    "note",
    "title",
    "border",
    "frame",
    "center",
    "bend",
    "fold",
    "etch",
    "mark",
    "engrave",
    "scribe",
    "hidden",
    "phantom",
    "ref",
    "reference",
    "viewport",
    "defpoints",
    "hatch",
    "callout",
    "balloon",
    "table",
    "bom",
    "rev",
    "revision",
    "format",
    "sheet",
    "construction",
    "layout",
)

_NON_CUT_LAYER_RE = re.compile(
    r"(?:^|[^a-z0-9])(" + "|".join(re.escape(tok) for tok in NON_CUT_LAYER_TOKENS) + r")(?:$|[^a-z0-9])",
    re.IGNORECASE,
)

# Evidence-anchored compliance & engineering gate patterns.
_GATE_PATTERNS: list[dict[str, Any]] = [
    {
        "code": "export_control_hard_stop",
        "category": "compliance",
        "severity": "hard_stop",
        "min_level": "L3",
        "title": "Export control / ITAR / EAR / CUI cue detected",
        "target_tab": "sources",
        "cloud_ai_block": True,
        "pattern": re.compile(
            r"\b("
            r"ITAR|EAR99|USML|ECCN|DDTC|CUI|CONTROLLED\s+UNCLASSIFIED|"
            r"EXPORT\s+CONTROLLED|22\s*CFR\s*12\d|15\s*CFR\s*7\d{2}|"
            r"NOFORN|DISTRIBUTION\s+STATEMENT\s+[BCDEF]"
            r")\b",
            re.IGNORECASE,
        ),
        "guidance": (
            "Hard stop: confirm export classification and authorized handling enclave before "
            "quoting or sharing technical data. Cloud AI routing is blocked."
        ),
    },
    {
        "code": "dfars_specialty_metals",
        "category": "compliance",
        "severity": "blocking",
        "min_level": "L2",
        "title": "DFARS / specialty metals / domestic melt requirement detected",
        "target_tab": "material",
        "cloud_ai_block": False,
        "pattern": re.compile(
            r"\b(DFARS|252\.225-7009|252\.225-7014|SPECIALTY\s+METALS|BUY\s+AMERICAN|DOMESTIC\s+MELT)\b",
            re.IGNORECASE,
        ),
        "guidance": "Verify compliant domestic/qualifying-country material sourcing and cert costs.",
    },
    {
        "code": "fai_quality_flowdown",
        "category": "compliance",
        "severity": "blocking",
        "min_level": "L2",
        "title": "AS9102 FAI / PPAP / quality flowdown detected",
        "target_tab": "review",
        "cloud_ai_block": False,
        "pattern": re.compile(
            r"\b("
            r"AS9102|FIRST\s+ARTICLE|\bFAI\b|\bFAIR\b|PPAP|AS9100|"
            r"SOURCE\s+INSPECTION|CERTIFICATE\s+OF\s+CONFORMANCE|"
            r"MILL\s+CERT|MATERIAL\s+CERT|100%\s*INSPECTION"
            r")\b",
            re.IGNORECASE,
        ),
        "guidance": "Include quality/FAI documentation labor and confirm AS9100D 8.2.3 flowdown scope.",
    },
    {
        "code": "special_process_nadcap",
        "category": "process",
        "severity": "blocking",
        "min_level": "L2",
        "title": "Special process / outside finishing / Nadcap cue detected",
        "target_tab": "processes",
        "cloud_ai_block": False,
        "pattern": re.compile(
            r"\b("
            r"NADCAP|ANODIZ\w*|CHEM\s*FILM|ALODINE|CHROMATE|PASSIVAT\w*|"
            r"HEAT\s*TREAT\w*|STRESS\s*RELIEF|\bNDT\b|NON-DESTRUCTIVE|"
            r"DYE\s+PENETRANT|MAG\s+PARTICLE|RADIOGRAPH\w*|X-RAY|"
            r"ZINC\s+PLAT\w*|NICKEL\s+PLAT\w*|POWDER\s+COAT|\bCARC\b|"
            r"AWS\s*D1[0-9.]*|CERTIFIED\s+WELD\w*"
            r")\b",
            re.IGNORECASE,
        ),
        "guidance": "Quote approved outside vendor / Nadcap special process lead time and minimum lot charges.",
    },
    {
        "code": "gdt_tight_tolerance",
        "category": "geometry",
        "severity": "blocking",
        "min_level": "L2",
        "title": "GD&T or tight tolerance callout detected",
        "target_tab": "processes",
        "cloud_ai_block": False,
        "pattern": re.compile(
            r"(\b(?:GD&T|ASME\s*Y14\.5|TRUE\s+POSITION|FLATNESS|PERPENDICULARITY|"
            r"PARALLELISM|CONCENTRICITY|RUNOUT|PROFILE\s+OF\s+A|DATUM\s+[A-Z])\b|"
            r"(?:±|\+/-)\s*0\.00[0-5]|(?:±|\+/-)\s*0\.0[1-5]\s*mm|"
            r"[\u2316\u23e5\u27c2\u2225\u25ce\u2312\u2313])",
            re.IGNORECASE,
        ),
        "guidance": "Specialist review required: verify machine capability, secondary machining, and CMM inspection time.",
    },
    {
        "code": "weld_requirement_detected",
        "category": "process",
        "severity": "warning",
        "min_level": "L2",
        "title": "Welding / weldment requirement detected",
        "target_tab": "processes",
        "cloud_ai_block": False,
        "pattern": re.compile(
            r"\b(FILLET\s+WELD|TIG\s+WELD|MIG\s+WELD|GMAW|GTAW|SPOT\s+WELD|SEAM\s+WELD|"
            r"WELD\s+ALL\s+AROUND|WELD\s+PER|WELDMENT)\b",
            re.IGNORECASE,
        ),
        "guidance": "Add explicit WeldRecipe operations with reviewed weld length, size, fit-up, and arc-on factor.",
    },
]

_DXF_BLOCKING_ISSUE_CODES = {
    "units_required",
    "unit_override_conflict",
    "open_contour",
    "intersecting_contours",
    "invalid_contour",
    "non_xy_geometry",
    "unsupported_entity",
    "no_flat_geometry",
    "topology_check_limit",
    "external_block",
    "block_extensions",
    "nonplanar_polyline",
}

_LEVEL_RANK: dict[TriageLevel, int] = {"L0": 0, "L1": 1, "L2": 2, "L3": 3}

_LEVEL_METADATA: dict[TriageLevel, dict[str, str]] = {
    "L0": {
        "label": "L0 · Flat Blank Rapid-Quote Candidate",
        "description": (
            "Clean 2D flat geometry with known units and zero compliance/special-process escalations. "
            "Still requires reviewed shop rates, quantities, and estimator sign-off before release."
        ),
    },
    "L1": {
        "label": "L1 · Auto-Draft Ready",
        "description": (
            "Deterministic geometry/package inputs can pre-populate an unreviewed draft estimate. "
            "Estimator resolves highlighted review tasks before approval."
        ),
    },
    "L2": {
        "label": "L2 · Specialist / Engineering Review Required",
        "description": (
            "Bent/unfold solids, special processes, GD&T/tight tolerances, quality flowdowns, or "
            "incomplete CAD/PDF extraction require specialist review."
        ),
    },
    "L3": {
        "label": "L3 · Hard Compliance Stop (Export Control)",
        "description": (
            "Export-control (ITAR/EAR/CUI) indicators detected. Cloud AI processing is blocked; "
            "confirm export classification and authorized handling before proceeding."
        ),
    },
}


def is_non_cut_layer(layer_name: str | None) -> bool:
    """Return True when a DXF layer name clearly indicates annotation/non-cut geometry."""
    if not layer_name:
        return False
    return bool(_NON_CUT_LAYER_RE.search(layer_name.strip()))


def _dec_str(value: float | Decimal | int) -> str:
    d = Decimal(str(value)).quantize(Decimal("0.000001"))
    normalized = format(d, "f").rstrip("0").rstrip(".")
    return normalized or "0"


def _slug(value: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "-", value.strip()).strip("-")
    return (cleaned[:60] or fallback).lower()


def _extract_dxf_candidate(file_rec: dict[str, Any]) -> dict[str, Any] | None:
    analysis = file_rec.get("analysis") or {}
    if analysis.get("kind") != "dxf":
        return None
    geometry = analysis.get("geometry") or {}
    if not geometry:
        return None

    raw_length = float(geometry.get("measured_length_mm") or 0.0)
    contours = geometry.get("contours") or []
    primitives = geometry.get("primitives") or []

    # Respect PR #506's precomputed cut_candidate_length_mm when present;
    # otherwise filter non-cut layers deterministically from contours/primitives.
    excluded_layers: set[str] = set()
    cut_layers: set[str] = set()
    valid_cut_contours: list[dict[str, Any]] = []
    excluded_length = 0.0

    for contour in contours:
        sources = contour.get("sources") or []
        layers = {str(s.get("layer") or "0") for s in sources if isinstance(s, dict)}
        if not layers:
            layers = {"0"}
        if all(is_non_cut_layer(layer) for layer in layers):
            excluded_layers.update(layers)
            excluded_length += float(contour.get("length_mm") or 0.0)
            continue
        cut_layers.update(layer for layer in layers if not is_non_cut_layer(layer))
        if contour.get("valid") and contour.get("closed"):
            valid_cut_contours.append(contour)

    if isinstance(geometry.get("cut_candidate_length_mm"), (int, float)):
        cut_length = float(geometry["cut_candidate_length_mm"])
    elif valid_cut_contours:
        cut_length = sum(float(c.get("length_mm") or 0.0) for c in valid_cut_contours)
    else:
        cut_length = 0.0
        for prim in primitives:
            layer = str((prim.get("source") or {}).get("layer") or "0")
            length = float(prim.get("length_mm") or 0.0)
            if is_non_cut_layer(layer):
                excluded_layers.add(layer)
                excluded_length += length
            else:
                cut_layers.add(layer)
                cut_length += length

    if isinstance(geometry.get("excluded_layer_length_mm"), (int, float)):
        excluded_length = float(geometry["excluded_layer_length_mm"])

    bounds = geometry.get("bounds_mm")
    width_mm = round(float(bounds[2]) - float(bounds[0]), 3) if isinstance(bounds, list) and len(bounds) == 4 else None
    height_mm = round(float(bounds[3]) - float(bounds[1]), 3) if isinstance(bounds, list) and len(bounds) == 4 else None

    units = analysis.get("units") or {}
    issue_codes = {str(i.get("code") or "") for i in (analysis.get("issues") or []) if isinstance(i, dict)}
    clean_flat = (
        bool(units.get("scale_to_mm"))
        and cut_length > 0
        and len(valid_cut_contours) > 0
        and int(geometry.get("unsupported_entity_count") or 0) == 0
        and not bool(issue_codes & _DXF_BLOCKING_ISSUE_CODES)
    )

    stem = PurePosixPath(str(file_rec.get("file_name") or "part")).stem
    return {
        "candidate_id": f"dxf-{file_rec['id']}",
        "kind": "dxf",
        "source_file_id": file_rec["id"],
        "source_file_name": file_rec["file_name"],
        "source_sha256": file_rec["sha256"],
        "part_name": stem,
        "definition_id": None,
        "occurrence_count": 1,
        "flat_pattern_status": "candidate" if clean_flat else "needs_review",
        "clean_flat_blank": clean_flat,
        "raw_measured_length_mm": round(raw_length, 3),
        "cut_candidate_length_mm": round(cut_length, 3),
        "excluded_layer_length_mm": round(excluded_length, 3),
        "excluded_layers": sorted(excluded_layers),
        "cut_layers": sorted(cut_layers),
        "candidate_pierces": len(valid_cut_contours),
        "thickness_mm": None,
        "width_mm": width_mm,
        "height_mm": height_mm,
        "area_mm2": (
            round(float(geometry["net_candidate_area_mm2"]), 2)
            if isinstance(geometry.get("net_candidate_area_mm2"), (int, float))
            else None
        ),
        "blocking_issue_codes": sorted(issue_codes & _DXF_BLOCKING_ISSUE_CODES),
    }


def _extract_step_candidates(file_rec: dict[str, Any]) -> list[dict[str, Any]]:
    analysis = file_rec.get("analysis") or {}
    if analysis.get("kind") != "step":
        return []
    geometry = analysis.get("geometry") or {}
    definitions = geometry.get("definitions") or []
    occurrences = geometry.get("occurrences") or []
    if not definitions:
        return []

    occ_counts: dict[str, int] = {}
    for occ in occurrences:
        if isinstance(occ, dict) and not occ.get("is_assembly"):
            def_id = str(occ.get("definition_id") or "")
            if def_id:
                occ_counts[def_id] = occ_counts.get(def_id, 0) + 1

    candidates: list[dict[str, Any]] = []
    for defn in definitions:
        if not isinstance(defn, dict) or defn.get("is_assembly"):
            continue
        def_id = str(defn.get("id") or "solid")
        flat = defn.get("flat_pattern") or {}
        flat_status = str(flat.get("status") or "unsupported")
        is_flat_candidate = flat_status == "candidate" and bool(defn.get("valid_brep"))
        bounds = flat.get("bounds_mm") if is_flat_candidate else defn.get("bounds_mm")
        width_mm = (
            round(float(bounds[2]) - float(bounds[0]), 3)
            if isinstance(bounds, list) and len(bounds) in (4, 6)
            else None
        )
        height_mm = (
            round(float(bounds[3]) - float(bounds[1]), 3)
            if isinstance(bounds, list) and len(bounds) in (4, 6)
            else None
        )
        cut_length = round(float(flat["cut_length_mm"]), 3) if is_flat_candidate and flat.get("cut_length_mm") else None
        contours = flat.get("contours") if is_flat_candidate else []
        pierces = len(contours) if isinstance(contours, list) and is_flat_candidate else None
        stem = PurePosixPath(str(file_rec.get("file_name") or "step")).stem
        part_name = str(defn.get("name") or f"{stem}-{def_id}")

        candidates.append(
            {
                "candidate_id": f"step-{file_rec['id']}-{_slug(def_id, 'solid')}",
                "kind": "step",
                "source_file_id": file_rec["id"],
                "source_file_name": file_rec["file_name"],
                "source_sha256": file_rec["sha256"],
                "part_name": part_name,
                "definition_id": def_id,
                "occurrence_count": occ_counts.get(def_id, 1),
                "flat_pattern_status": flat_status,
                "flat_pattern_reason": flat.get("reason"),
                "clean_flat_blank": is_flat_candidate,
                "raw_measured_length_mm": cut_length,
                "cut_candidate_length_mm": cut_length,
                "excluded_layer_length_mm": 0.0,
                "excluded_layers": [],
                "cut_layers": [],
                "candidate_pierces": pierces,
                "thickness_mm": (
                    round(float(flat["thickness_mm"]), 4)
                    if is_flat_candidate and flat.get("thickness_mm") is not None
                    else None
                ),
                "width_mm": width_mm,
                "height_mm": height_mm,
                "area_mm2": (
                    round(float(flat["area_mm2"]), 2)
                    if is_flat_candidate and flat.get("area_mm2") is not None
                    else None
                ),
                "blocking_issue_codes": [] if is_flat_candidate else ["unfold_unavailable"],
            }
        )
    return candidates


def _iter_text_sources(file_rec: dict[str, Any]) -> list[tuple[str, str]]:
    """Yield (location_label, text_snippet) pairs for every scannable text source in a file."""
    chunks: list[tuple[str, str]] = []
    file_name = str(file_rec.get("file_name") or "file")
    chunks.append((f"{file_name} (filename)", file_name))

    analysis = file_rec.get("analysis") or {}
    for page in analysis.get("pages") or []:
        if isinstance(page, dict) and page.get("text"):
            page_no = page.get("page_number", "?")
            chunks.append((f"{file_name} p.{page_no}", str(page["text"])))

    for obs in analysis.get("observations") or []:
        if isinstance(obs, dict) and obs.get("text") and obs.get("kind") != "page_text":
            src = obs.get("source") or {}
            layer = src.get("layer")
            loc = f"{file_name} layer:{layer}" if layer else f"{file_name} text"
            chunks.append((loc, str(obs["text"])))

    table = analysis.get("table") or {}
    rows = table.get("rows") or []
    if rows:
        joined_rows = "\n".join(
            " ".join(str(cell) for cell in (row.get("cells") or [])) for row in rows[:500] if isinstance(row, dict)
        )
        if joined_rows.strip():
            chunks.append((f"{file_name} table", joined_rows))

    return chunks


def _elevate(current: TriageLevel, candidate: TriageLevel) -> TriageLevel:
    return candidate if _LEVEL_RANK[candidate] > _LEVEL_RANK[current] else current


def _tab_for_issue_path(path: str) -> str:
    if path.startswith("files.") or path.startswith("source_reviews"):
        return "sources"
    if path.startswith(("parts.", "roots.", "bom.")):
        return "assembly"
    if path.startswith("operations."):
        return "processes"
    if path.startswith("materials."):
        return "material"
    if path.startswith("hardware."):
        return "hardware"
    return "review"


def generate_clarification_draft(
    quote_title: str,
    files: list[dict[str, Any]],
    gates: list[dict[str, Any]],
    geometry_candidates: list[dict[str, Any]],
    plan: QuotePlan,
) -> dict[str, Any]:
    """Generate a customer-facing clarification RFI draft for genuine missing/ambiguous items.

    Never exposes internal margins, shop rates, or cost figures.
    """
    questions: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    def add_q(
        key: str, priority: Literal["high", "medium"], category: str, file_ref: str | None, question: str, why: str
    ):
        if key in seen_keys:
            return
        seen_keys.add(key)
        questions.append(
            {
                "id": f"rfi-{len(questions) + 1}",
                "priority": priority,
                "category": category,
                "file_ref": file_ref,
                "question": question,
                "why_needed": why,
            }
        )

    for gate in gates:
        code = gate["code"]
        file_ref = gate.get("file_name")
        if code == "export_control_hard_stop":
            add_q(
                f"export:{file_ref}",
                "high",
                "compliance",
                file_ref,
                f"Please confirm the export-control classification (ITAR/USML, EAR/ECCN, or EAR99/non-controlled) for {file_ref or 'this RFQ package'}.",
                "Required to assign compliant handling and authorized manufacturing/sub-tier routing before quoting.",
            )
        elif code == "geometry_unfold_required":
            add_q(
                f"unfold:{file_ref}",
                "high",
                "geometry",
                file_ref,
                f"Please provide developed flat-pattern DXFs or confirm the target bend radius / K-factor and material thickness for the formed part(s) in {file_ref or 'the STEP model'}.",
                "Required to confirm flat blank size, bend sequence, and tooling feasibility.",
            )
        elif code == "geometry_dxf_units":
            add_q(
                f"dxf-units:{file_ref}",
                "high",
                "geometry",
                file_ref,
                f"Please confirm the intended physical drawing units (inches vs. millimeters) for {file_ref or 'the DXF file'}.",
                "The DXF header omits or conflicts with unit metadata; confirming units prevents 25.4x scale errors.",
            )
        elif code == "geometry_dxf_topology":
            add_q(
                f"dxf-topo:{file_ref}",
                "high",
                "geometry",
                file_ref,
                f"Please confirm which layers represent cut profiles vs. bend/etch/reference lines and supply clean closed contours for {file_ref or 'the DXF file'}.",
                "Open, overlapping, or unsupported entities prevent unambiguous laser cut-path measurement.",
            )
        elif code == "ocr_or_parse_incomplete":
            add_q(
                f"ocr:{file_ref}",
                "high",
                "documentation",
                file_ref,
                f"Please provide a searchable/vector PDF or clear drawing revision for {file_ref or 'the attached drawing'} (scanned or unreadable pages detected).",
                "Ensures title-block specs, tolerances, and notes are captured accurately without transcription error.",
            )
        elif code == "special_process_nadcap":
            add_q(
                f"special-proc:{file_ref}",
                "medium",
                "process",
                file_ref,
                f"Please confirm the governing finish/special-process specification (and whether Nadcap-accredited processing or approved vendor list applies) referenced in {file_ref or 'the RFQ'}.",
                "Outside special processes and certifications directly impact lead time and lot-minimum pricing.",
            )
        elif code == "fai_quality_flowdown":
            add_q(
                f"fai:{file_ref}",
                "medium",
                "quality",
                file_ref,
                f"Please confirm required quality deliverables (AS9102 FAI, material/mill certs, CoC, or source inspection) for {file_ref or 'this package'}.",
                "Clarifies first-article inspection scope and certification flowdowns prior to award.",
            )
        elif code == "dfars_specialty_metals":
            add_q(
                f"dfars:{file_ref}",
                "medium",
                "material",
                file_ref,
                f"Please confirm whether DFARS 252.225-7009 specialty metals / domestic-melt certifications are required for {file_ref or 'this RFQ'}.",
                "Determines qualifying mill stock sourcing and material lead time.",
            )
        elif code == "gdt_tight_tolerance":
            add_q(
                f"gdt:{file_ref}",
                "medium",
                "engineering",
                file_ref,
                f"Please confirm critical-to-quality (CTQ) datums and inspection requirements for tight-tolerance / GD&T callouts in {file_ref or 'the drawing'}.",
                "Determines whether secondary machining or CMM inspection is required beyond standard sheet-metal tolerances.",
            )

    if not plan.roots and files:
        add_q(
            "qty-missing",
            "medium",
            "commercial",
            None,
            "Please confirm order quantity breaks and target delivery date(s) for each part in this RFQ.",
            "Setup amortization, sheet nesting yield, and hardware price breaks depend on lot quantities.",
        )

    if geometry_candidates and not plan.materials:
        add_q(
            "material-spec",
            "medium",
            "material",
            None,
            "Please confirm exact material alloy, temper/grade, and thickness (gauge or mm/in) for each fabricated part.",
            "Required to verify stock availability, cut speeds, and bend allowances.",
        )

    subject = f"RFQ Clarification Needed: {quote_title or 'Fabrication Package'}"
    if questions:
        lines = [
            "Hello,",
            "",
            f"Thank you for sending over the RFQ package for {quote_title or 'this fabrication project'}. "
            "Before finalizing pricing and lead time, could you please clarify the following items?",
            "",
        ]
        for idx, q in enumerate(questions, 1):
            ref = f" [{q['file_ref']}]" if q["file_ref"] else ""
            lines.append(f"{idx}.{ref} {q['question']}")
        lines.extend(
            ["", "Once confirmed, we will finalize and return your formal quotation promptly.", "", "Thank you,"]
        )
        body = "\n".join(lines)
    else:
        body = (
            f"No customer clarification gaps were automatically detected for {quote_title or 'this package'}. "
            "Review all attached source files and estimator tasks before releasing the quote."
        )

    return {
        "subject": subject,
        "question_count": len(questions),
        "questions": questions,
        "plain_text_body": body,
    }


def evaluate_intake_triage(
    files: list[dict[str, Any]],
    plan: QuotePlan | dict[str, Any],
    *,
    quote_title: str = "",
    calculation: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deterministically triage an RFQ package into L0-L3, extract geometry candidates,
    build an exception-first estimator review queue, and draft customer clarifications.
    """
    validated_plan = QuotePlan.model_validate(plan.model_dump() if isinstance(plan, QuotePlan) else plan)
    gates: list[dict[str, Any]] = []
    geometry_candidates: list[dict[str, Any]] = []
    cloud_ai_blocked = False
    has_non_flat_source = False
    has_csv_or_pdf = False

    def add_gate(
        *,
        code: str,
        category: str,
        severity: Literal["hard_stop", "blocking", "warning"],
        min_level: TriageLevel,
        title: str,
        message: str,
        target_tab: str,
        file_rec: dict[str, Any] | None = None,
        matched_terms: list[str] | None = None,
        location: str | None = None,
    ) -> None:
        gates.append(
            {
                "id": f"gate-{len(gates) + 1}",
                "code": code,
                "category": category,
                "severity": severity,
                "min_level": min_level,
                "title": title,
                "message": message,
                "target_tab": target_tab,
                "file_id": file_rec["id"] if file_rec else None,
                "file_name": file_rec["file_name"] if file_rec else None,
                "location": location,
                "matched_terms": matched_terms or [],
            }
        )

    for file_rec in files:
        analysis = file_rec.get("analysis") or {}
        kind = str(analysis.get("kind") or "")
        status = str(analysis.get("status") or "")

        if kind == "nest":
            continue

        # 1. Text/content compliance & technical cue scan
        text_chunks = _iter_text_sources(file_rec)
        for spec in _GATE_PATTERNS:
            hits: list[str] = []
            first_loc: str | None = None
            for loc, text in text_chunks:
                found = spec["pattern"].findall(text)
                if found:
                    if first_loc is None:
                        first_loc = loc
                    for item in found:
                        token = item if isinstance(item, str) else next((x for x in item if x), "")
                        norm = " ".join(token.split()).upper()
                        if norm and norm not in hits:
                            hits.append(norm)
            if hits:
                if spec["cloud_ai_block"]:
                    cloud_ai_blocked = True
                add_gate(
                    code=spec["code"],
                    category=spec["category"],
                    severity=spec["severity"],
                    min_level=spec["min_level"],
                    title=spec["title"],
                    message=f"{spec['guidance']} Matched: {', '.join(hits[:5])}.",
                    target_tab=spec["target_tab"],
                    file_rec=file_rec,
                    matched_terms=hits[:8],
                    location=first_loc,
                )

        # 2. Parser status / OCR completeness check
        if status in ("error", "parser_unavailable", "unsupported"):
            add_gate(
                code="ocr_or_parse_incomplete",
                category="geometry",
                severity="blocking",
                min_level="L2",
                title=f"Source file parse incomplete ({status})",
                message=f"{file_rec['file_name']} finished with status '{status}'. Review the original file manually.",
                target_tab="sources",
                file_rec=file_rec,
            )
            has_non_flat_source = True

        if kind == "pdf":
            has_csv_or_pdf = True
            ocr_pages = [
                p.get("page_number")
                for p in (analysis.get("pages") or [])
                if isinstance(p, dict) and p.get("status") in ("ocr_required", "error", "partial")
            ]
            if ocr_pages:
                add_gate(
                    code="ocr_or_parse_incomplete",
                    category="geometry",
                    severity="blocking",
                    min_level="L2",
                    title="Scanned / OCR-required PDF page(s) detected",
                    message=(
                        f"{file_rec['file_name']} has non-text or partial pages ({', '.join(str(p) for p in ocr_pages[:8])}). "
                        "Inspect the drawing visually or request a vector PDF."
                    ),
                    target_tab="sources",
                    file_rec=file_rec,
                )

        if kind == "csv":
            has_csv_or_pdf = True
            add_gate(
                code="bom_table_review_required",
                category="commercial",
                severity="warning",
                min_level="L1",
                title="CSV BOM / supplier table requires explicit mapping",
                message=(
                    f"{file_rec['file_name']} contains raw tabular rows. Confirm part numbers, "
                    "quantities, pack units, and make/buy boundaries manually."
                ),
                target_tab="sources",
                file_rec=file_rec,
            )

        # 3. DXF geometry extraction & gates
        if kind == "dxf":
            dxf_cand = _extract_dxf_candidate(file_rec)
            if dxf_cand:
                geometry_candidates.append(dxf_cand)
                if not dxf_cand["clean_flat_blank"]:
                    has_non_flat_source = True
            issue_codes = {str(i.get("code") or "") for i in (analysis.get("issues") or []) if isinstance(i, dict)}
            if issue_codes & {"units_required", "unit_override_conflict"}:
                has_non_flat_source = True
                add_gate(
                    code="geometry_dxf_units",
                    category="geometry",
                    severity="blocking",
                    min_level="L2",
                    title="DXF unit declaration missing or overridden",
                    message=f"Confirm physical units for {file_rec['file_name']} before costing cut lengths.",
                    target_tab="sources",
                    file_rec=file_rec,
                )
            topo_issues = sorted(
                issue_codes & (_DXF_BLOCKING_ISSUE_CODES - {"units_required", "unit_override_conflict"})
            )
            if topo_issues:
                has_non_flat_source = True
                add_gate(
                    code="geometry_dxf_topology",
                    category="geometry",
                    severity="blocking",
                    min_level="L2",
                    title="DXF geometry has open, intersecting, or unsupported entities",
                    message=f"{file_rec['file_name']} flagged: {', '.join(topo_issues)}. Verify cut contours before nesting.",
                    target_tab="sources",
                    file_rec=file_rec,
                )

        # 4. STEP geometry extraction & unfold gates
        if kind == "step":
            step_cands = _extract_step_candidates(file_rec)
            geometry_candidates.extend(step_cands)
            unfold_status = ((analysis.get("geometry") or {}).get("unfold") or {}).get("status")
            non_flat_defs = [c for c in step_cands if not c["clean_flat_blank"]]
            if unfold_status == "unsupported" or non_flat_defs:
                has_non_flat_source = True
                add_gate(
                    code="geometry_unfold_required",
                    category="geometry",
                    severity="blocking",
                    min_level="L2",
                    title="Formed / bent STEP solid requires flat pattern or unfold review",
                    message=(
                        f"{file_rec['file_name']} contains {len(non_flat_defs) or 'one or more'} non-flat solid(s) "
                        "that cannot be auto-unfolded. Supply developed flat DXF(s) or enter bend allowance manually."
                    ),
                    target_tab="processes",
                    file_rec=file_rec,
                )

    # Compute L0-L3 triage level
    non_nest_files = [f for f in files if (f.get("analysis") or {}).get("kind") != "nest"]
    if not non_nest_files:
        triage_level: TriageLevel = "L1"
    else:
        level: TriageLevel = "L0"
        if has_csv_or_pdf or has_non_flat_source or not geometry_candidates:
            level = _elevate(level, "L1")
        for gate in gates:
            level = _elevate(level, gate["min_level"])
        triage_level = level

    # Exception-first estimator review queue
    review_tasks: list[dict[str, Any]] = []

    # 1. Hard-stop & technical/compliance gates first
    for gate in gates:
        priority = 1 if gate["severity"] == "hard_stop" else (3 if gate["severity"] == "blocking" else 4)
        review_tasks.append(
            {
                "id": f"task-{gate['id']}",
                "priority": priority,
                "severity": gate["severity"],
                "category": gate["category"],
                "code": gate["code"],
                "title": gate["title"],
                "detail": gate["message"],
                "target_tab": gate["target_tab"],
                "file_id": gate["file_id"],
                "path": f"files.{gate['file_id']}" if gate["file_id"] else "",
            }
        )

    # 2. Unreviewed source files
    reviews_by_file = {r.file_id: r for r in validated_plan.source_reviews}
    for file_rec in non_nest_files:
        rev = reviews_by_file.get(file_rec["id"])
        if rev is None or rev.sha256 != file_rec["sha256"] or not rev.note.strip():
            review_tasks.append(
                {
                    "id": f"task-source-review-{file_rec['id']}",
                    "priority": 2,
                    "severity": "blocking",
                    "category": "source_review",
                    "code": "source_review_required",
                    "title": f"Record source disposition for {file_rec['file_name']}",
                    "detail": "Confirm how this file's requirements are represented in the quote plan or explicitly exclude it.",
                    "target_tab": "sources",
                    "file_id": file_rec["id"],
                    "path": f"files.{file_rec['id']}",
                }
            )

    # 3. No files uploaded yet
    if not non_nest_files:
        review_tasks.append(
            {
                "id": "task-upload-rfq-package",
                "priority": 2,
                "severity": "warning",
                "category": "source_review",
                "code": "no_source_files",
                "title": "Upload RFQ drawings, CAD (DXF/STEP), or BOM files",
                "detail": "Attach customer source files to run deterministic L0-L3 triage and generate a review-gated auto-draft.",
                "target_tab": "sources",
                "file_id": None,
                "path": "files",
            }
        )

    # 4. Calculation blockers/warnings (deduplicated against source_review_required)
    if calculation and isinstance(calculation.get("issues"), list):
        for idx, issue in enumerate(calculation["issues"]):
            if not isinstance(issue, dict):
                continue
            code = str(issue.get("code") or "")
            if code == "source_review_required":
                continue
            path = str(issue.get("path") or "")
            sev = "blocking" if issue.get("severity") == "blocking" else "warning"
            review_tasks.append(
                {
                    "id": f"task-calc-{idx + 1}",
                    "priority": 4 if sev == "blocking" else 5,
                    "severity": sev,
                    "category": _tab_for_issue_path(path),
                    "code": code,
                    "title": str(issue.get("message") or code),
                    "detail": f"Calculation check on {path or 'quote plan'} ({code}).",
                    "target_tab": _tab_for_issue_path(path),
                    "file_id": None,
                    "path": path,
                }
            )

    sev_rank = {"hard_stop": 0, "blocking": 1, "warning": 2}
    review_tasks.sort(key=lambda t: (t["priority"], sev_rank.get(t["severity"], 9), t["id"]))

    clarification = generate_clarification_draft(
        quote_title=quote_title,
        files=non_nest_files,
        gates=gates,
        geometry_candidates=geometry_candidates,
        plan=validated_plan,
    )

    meta = _LEVEL_METADATA[triage_level]
    return {
        "triage_version": TRIAGE_VERSION,
        "triage_level": triage_level,
        "triage_label": meta["label"] if non_nest_files else "L1 · Awaiting Source Package",
        "triage_description": (
            meta["description"]
            if non_nest_files
            else "Upload DXF, STEP, PDF, or CSV files to run L0-L3 triage and pre-populate an auto-draft estimate."
        ),
        "cloud_ai_blocked": cloud_ai_blocked,
        "auto_draft_ready": bool(geometry_candidates or gates),
        "gates": gates,
        "geometry_candidates": geometry_candidates,
        "review_tasks": review_tasks,
        "clarification_draft": clarification,
        "summary_metrics": {
            "source_file_count": len(non_nest_files),
            "geometry_candidate_count": len(geometry_candidates),
            "clean_flat_blank_count": sum(1 for c in geometry_candidates if c["clean_flat_blank"]),
            "hard_stop_count": sum(1 for g in gates if g["severity"] == "hard_stop"),
            "blocking_gate_count": sum(1 for g in gates if g["severity"] == "blocking"),
            "warning_gate_count": sum(1 for g in gates if g["severity"] == "warning"),
            "review_task_count": len(review_tasks),
            "clarification_question_count": clarification["question_count"],
        },
    }


def build_auto_draft_plan(
    current_plan: QuotePlan | dict[str, Any],
    files: list[dict[str, Any]],
    *,
    quote_title: str = "",
    default_quantity: Decimal = Decimal("1"),
    include_assumptions: bool = True,
    mode: Literal["merge", "replace_unreviewed"] = "merge",
) -> tuple[QuotePlan, dict[str, Any]]:
    """Build a review-gated QuotePlan candidate from deterministic CAD/document triage.

    Safety invariants:
    - Never modifies or deletes any item with ``reviewed=True``.
    - Every generated PartDefinition, OperationLine, and Assumption has ``reviewed=False``
      and an explicit ``file_name; SHA-256 <hash>`` source anchor.
    - Rates, speeds, and pierce times remain ``None`` (never fabricated).
    - Idempotent under ``mode="merge"`` via deterministic IDs.
    """
    if default_quantity <= 0:
        raise ValueError("default_quantity must be greater than zero")

    base_plan = QuotePlan.model_validate(
        current_plan.model_dump() if isinstance(current_plan, QuotePlan) else current_plan
    )
    triage = evaluate_intake_triage(files, base_plan, quote_title=quote_title)

    parts = list(base_plan.parts)
    roots = list(base_plan.roots)
    bom = list(base_plan.bom)
    operations = list(base_plan.operations)
    assumptions = list(base_plan.assumptions)

    if mode == "replace_unreviewed":
        # Preserve all human-reviewed items; strip prior unreviewed auto-draft items only.
        removed_part_ids = {p.id for p in parts if p.id.startswith("auto-") and not p.evidence.reviewed}
        parts = [p for p in parts if p.id not in removed_part_ids]
        roots = [r for r in roots if r.part_id not in removed_part_ids]
        bom = [
            b
            for b in bom
            if not (b.id.startswith("auto-") and (b.parent_id in removed_part_ids or b.child_id in removed_part_ids))
        ]
        operations = [o for o in operations if not (o.id.startswith("auto-") and not o.evidence.reviewed)]
        assumptions = [a for a in assumptions if not (a.id.startswith("auto-") and not a.reviewed)]

    part_ids = {p.id for p in parts}
    root_part_ids = {r.part_id for r in roots}
    bom_ids = {b.id for b in bom}
    op_ids = {o.id for o in operations}
    assumption_ids = {a.id for a in assumptions}

    added_parts: list[str] = []
    added_operations: list[str] = []
    added_bom_edges: list[str] = []
    added_assumptions: list[str] = []

    # Group STEP candidates by file so multi-part STEP assemblies get a proper parent assembly + BOM edges.
    step_by_file: dict[int, list[dict[str, Any]]] = {}
    dxf_candidates: list[dict[str, Any]] = []
    for cand in triage["geometry_candidates"]:
        if cand["kind"] == "dxf":
            dxf_candidates.append(cand)
        elif cand["kind"] == "step":
            step_by_file.setdefault(int(cand["source_file_id"]), []).append(cand)

    def add_part(part: PartDefinition) -> None:
        if part.id not in part_ids:
            parts.append(part)
            part_ids.add(part.id)
            added_parts.append(part.id)

    def add_root(part_id: str, qty: Decimal) -> None:
        if part_id not in root_part_ids:
            roots.append(RootDemand(part_id=part_id, quantity=qty))
            root_part_ids.add(part_id)

    def add_bom(edge: BomEdge) -> None:
        if edge.id not in bom_ids:
            bom.append(edge)
            bom_ids.add(edge.id)
            added_bom_edges.append(edge.id)

    def add_op(op: OperationLine) -> None:
        if op.id not in op_ids:
            operations.append(op)
            op_ids.add(op.id)
            added_operations.append(op.id)

    # 1. DXF candidates
    for cand in dxf_candidates:
        part_id = f"auto-part-{cand['candidate_id']}"
        src = f"{cand['source_file_name']}; SHA-256 {cand['source_sha256']}"
        filter_note = (
            f"Filtered non-cut layers ({', '.join(cand['excluded_layers'])}), excluding "
            f"{cand['excluded_layer_length_mm']} mm of non-cut geometry."
            if cand["excluded_layers"]
            else "No non-cut layers excluded; verify all DXF layers against drawing."
        )
        add_part(
            PartDefinition(
                id=part_id,
                name=cand["part_name"],
                make_or_buy="make",
                costing_complete=False,
                evidence=Evidence(
                    reviewed=False,
                    source=src,
                    status="measured",
                    note=(
                        f"Auto-drafted from DXF ({cand['width_mm']} x {cand['height_mm']} mm bounds). "
                        "Confirm make/buy, material, thickness, and demand quantity."
                    ),
                ),
            )
        )
        add_root(part_id, default_quantity)

        cut_mm = cand.get("cut_candidate_length_mm") or 0.0
        if cut_mm > 0:
            pierces = int(cand.get("candidate_pierces") or 0)
            add_op(
                OperationLine(
                    id=f"auto-op-laser-{cand['candidate_id']}",
                    part_id=part_id,
                    name=f"Laser · {cand['part_name']}",
                    process="laser",
                    setup_basis="per_quote",
                    run_basis="per_unit",
                    batch_size=Decimal("1"),
                    recipe=LaserRecipe(
                        kind="laser",
                        cuts=[
                            LaserCutClass(
                                cut_length_mm=Decimal(_dec_str(cut_mm)),
                                speed_mm_per_second=None,
                                pierces=pierces,
                                pierce_seconds=None,
                            )
                        ],
                        noncut_machine_seconds=None,
                        labor_seconds=None,
                        speed_includes_dynamics=False,
                        dynamics_allowance_seconds=None,
                    ),
                    evidence=Evidence(
                        reviewed=False,
                        source=src,
                        status="measured",
                        note=(
                            f"Auto-drafted laser cut candidate: {cut_mm} mm cut length, {pierces} closed-contour "
                            f"pierces. {filter_note} Review speed, pierce time, dynamics allowance, and shop rates."
                        ),
                    ),
                )
            )

    # 2. STEP candidates (grouped by file to preserve multi-occurrence assembly BOM)
    for file_id, group in step_by_file.items():
        first = group[0]
        src = f"{first['source_file_name']}; SHA-256 {first['source_sha256']}"
        is_multi = len(group) > 1
        assembly_part_id: str | None = None
        if is_multi:
            stem = PurePosixPath(str(first["source_file_name"])).stem
            assembly_part_id = f"auto-assy-step-{file_id}"
            add_part(
                PartDefinition(
                    id=assembly_part_id,
                    name=f"{stem} (STEP Assembly)",
                    make_or_buy="make",
                    costing_complete=False,
                    evidence=Evidence(
                        reviewed=False,
                        source=src,
                        status="measured",
                        note=(
                            f"Auto-drafted parent assembly for {len(group)} unique STEP leaf definitions. "
                            "Confirm assembly operations, welding, and hardware."
                        ),
                    ),
                )
            )
            add_root(assembly_part_id, default_quantity)

        for cand in group:
            part_id = f"auto-part-{cand['candidate_id']}"
            occ_qty = Decimal(str(max(1, int(cand.get("occurrence_count") or 1))))
            thick_note = (
                f"Candidate thickness {cand['thickness_mm']} mm."
                if cand.get("thickness_mm") is not None
                else "Thickness/unfold requires estimator review."
            )
            add_part(
                PartDefinition(
                    id=part_id,
                    name=cand["part_name"],
                    make_or_buy="make",
                    costing_complete=False,
                    evidence=Evidence(
                        reviewed=False,
                        source=src,
                        status="measured",
                        note=(
                            f"Auto-drafted from STEP definition {cand['definition_id']} "
                            f"({occ_qty} occurrence(s)). {thick_note}"
                        ),
                    ),
                )
            )
            if assembly_part_id:
                add_bom(
                    BomEdge(
                        id=f"auto-bom-{cand['candidate_id']}",
                        parent_id=assembly_part_id,
                        child_id=part_id,
                        quantity=occ_qty,
                    )
                )
            else:
                add_root(part_id, default_quantity * occ_qty)

            if cand["clean_flat_blank"] and (cand.get("cut_candidate_length_mm") or 0) > 0:
                cut_mm = float(cand["cut_candidate_length_mm"])
                pierces = int(cand.get("candidate_pierces") or 0)
                add_op(
                    OperationLine(
                        id=f"auto-op-laser-{cand['candidate_id']}",
                        part_id=part_id,
                        name=f"Laser · {cand['part_name']}",
                        process="laser",
                        setup_basis="per_quote",
                        run_basis="per_unit",
                        batch_size=Decimal("1"),
                        recipe=LaserRecipe(
                            kind="laser",
                            cuts=[
                                LaserCutClass(
                                    cut_length_mm=Decimal(_dec_str(cut_mm)),
                                    speed_mm_per_second=None,
                                    pierces=pierces,
                                    pierce_seconds=None,
                                )
                            ],
                            noncut_machine_seconds=None,
                            labor_seconds=None,
                            speed_includes_dynamics=False,
                            dynamics_allowance_seconds=None,
                        ),
                        evidence=Evidence(
                            reviewed=False,
                            source=src,
                            status="measured",
                            note=(
                                f"Auto-drafted from flat prismatic STEP cap faces: {cut_mm} mm cut length, "
                                f"{pierces} contour(s), {cand.get('thickness_mm')} mm thick. "
                                "Review speed, pierce time, dynamics allowance, and shop rates."
                            ),
                        ),
                    )
                )
            else:
                add_op(
                    OperationLine(
                        id=f"auto-op-form-{cand['candidate_id']}",
                        part_id=part_id,
                        name=f"Form / Unfold Review · {cand['part_name']}",
                        process="brake",
                        setup_basis="per_quote",
                        run_basis="per_unit",
                        batch_size=Decimal("1"),
                        recipe=BrakeRecipe(
                            kind="brake",
                            hits=0,
                            seconds_per_hit=None,
                            handling_seconds=None,
                            inspection_seconds=None,
                            crew_size=1,
                            machine_seconds=None,
                            feasibility_reviewed=False,
                        ),
                        evidence=Evidence(
                            reviewed=False,
                            source=src,
                            status="assumption",
                            note=(
                                f"Non-flat STEP solid ({cand.get('flat_pattern_reason') or 'unfold unavailable'}). "
                                "Supply developed flat DXF and confirm hit count, tooling feasibility, and rates."
                            ),
                        ),
                    )
                )

    # 3. Compliance & technical gate assumptions (unreviewed blockers until estimator dispositions)
    if include_assumptions:
        for gate in triage["gates"]:
            if gate["severity"] not in ("hard_stop", "blocking"):
                continue
            aid = f"auto-gate-{gate['code']}-{gate['file_id'] or 'pkg'}"
            if aid in assumption_ids:
                continue
            assumptions.append(
                Assumption(
                    id=aid,
                    description=f"[{gate['min_level']} Gate] {gate['title']}: {gate['message']}",
                    reviewed=False,
                    source=gate.get("location") or gate.get("file_name") or "RFQ intake triage",
                )
            )
            assumption_ids.add(aid)
            added_assumptions.append(aid)

    next_plan = base_plan.model_copy(
        update={
            "parts": parts,
            "roots": roots,
            "bom": bom,
            "operations": operations,
            "assumptions": assumptions,
        }
    )
    # Revalidate strictly
    validated = QuotePlan.model_validate(next_plan.model_dump())
    summary = {
        "mode": mode,
        "triage_level": triage["triage_level"],
        "cloud_ai_blocked": triage["cloud_ai_blocked"],
        "parts_added": len(added_parts),
        "operations_added": len(added_operations),
        "bom_edges_added": len(added_bom_edges),
        "assumptions_added": len(added_assumptions),
        "added_part_ids": added_parts,
        "added_operation_ids": added_operations,
        "added_assumption_ids": added_assumptions,
    }
    return validated, summary
