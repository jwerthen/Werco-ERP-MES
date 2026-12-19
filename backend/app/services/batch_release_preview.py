"""Dry-run of a batch release. Reads the active BOM and released routings. Writes nothing.

Grouped child quantities are the line's quantity per unit, including scrap, times the
batch size. The batch size is the request's ``batch_quantity``. Nothing here assumes 4.

A batch line whose component has no active BOM is one parallel operation. A batch line
whose component has a released routing, or whose BOM line names a work center, is one
routable subassembly: the preview emits that component itself and does not walk its
child BOM. An unrouted container with no line work center is a set: the preview takes
one level of that set's make lines and does not walk further. Every child operation
sits on sequence 10.
A member routing with more than one active step keeps the first step and names the rest.

When a child part has a released routing, the first active step supplies the work
center and the process-sheet source, as before. When it has none, the operation is
synthesized as ``<PN> - <name>``, truncated to the 255-character operation-name
column, and the work center comes from the BOM line, then from
``group_work_centers`` for that release group. Neither a routing nor a work
center is a 409. The same unrouted part stays one operation: two lines that
resolve to different work centers are a 409, because two operations for one
``component_part_id`` would break the piece-total rule.

Unit jobs copy the housing's own released routing, one job per supplied unit label,
quantity 1, sequenced. When ``unit_work_order_ids`` is set, those existing draft
unit jobs are listed instead and no new unit work order is planned. An attached
draft that still carries auto-routed component steps for a grouped child is shown
without those steps; create removes the unworked ones. Laser nests and
``parent_work_order_id`` are not read or written.
"""

from __future__ import annotations

from collections import OrderedDict
from typing import Dict, List, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.models.bom import BOM, BOMItem
from app.models.part import Part, PartType
from app.models.routing import RoutingOperation
from app.models.work_center import WorkCenter
from app.schemas.batch_release import (
    BatchReleasePreviewOperation,
    BatchReleasePreviewRequest,
    BatchReleasePreviewResponse,
    BatchReleasePreviewWarning,
    BatchReleasePreviewWorkOrder,
)
from app.services.batch_release_attach import (
    assert_overlaps_removable,
    attaching_existing_units,
    grouped_component_ids,
    load_attachable_units,
    overlapping_unit_operations,
    preview_units_from_existing,
)
from app.services.bom_revision_service import dead_component_reason, tenant_component_parts
from app.services.work_order_process_sheet_service import released_routings_by_part

_CHILD_SEQUENCE = 10
_OPERATION_NAME_MAX = 255


def _active_bom(db: Session, part_id: int, company_id: int) -> Optional[BOM]:
    """Same predicate as work-order creation: active, not deleted, this company."""
    return (
        db.query(BOM)
        .filter(
            BOM.part_id == part_id,
            BOM.company_id == company_id,
            BOM.is_active == True,  # noqa: E712
            BOM.is_deleted == False,  # noqa: E712
        )
        .first()
    )


def _lines(db: Session, bom: BOM, company_id: int) -> List[BOMItem]:
    return (
        db.query(BOMItem)
        .filter(BOMItem.bom_id == bom.id, BOMItem.company_id == company_id)
        .order_by(BOMItem.item_number.asc(), BOMItem.id.asc())
        .all()
    )


def _per_unit(quantity: Optional[float], scrap_factor: Optional[float]) -> float:
    return float(quantity or 0) * (1 + float(scrap_factor or 0))


def _active_steps(routing) -> List[RoutingOperation]:
    if routing is None:
        return []
    return [step for step in sorted(routing.operations, key=lambda row: row.sequence) if step.is_active]


def _warn(warnings: List[BatchReleasePreviewWarning], code: str, message: str) -> None:
    warnings.append(BatchReleasePreviewWarning(code=code, message=message))


def _has_released_routing(routings: Dict[int, object], part_id: int) -> bool:
    routing = routings.get(part_id)
    return bool(_active_steps(routing))


def batch_line_is_routable_subassembly(line: BOMItem, component: Part, routings: Dict[int, object]) -> bool:
    """True when the Batch line already names how to make the component itself.

    A released routing or an explicit line work center means one operation for
    that subassembly. Child-BOM explosion stays for an unrouted container with
    no line work center, whose make children carry the routings or work centers.
    """
    return line.work_center_id is not None or _has_released_routing(routings, component.id)


def batch_component_is_routable_subassembly(lines: List[BOMItem], component: Part, routings: Dict[int, object]) -> bool:
    """True when any Batch line for this component in the group is routable.

    Repeated lines for the same unrouted subassembly share one explosion
    decision. A blank sibling line does not explode a child BOM that another
    line already kept by naming a work center.
    """
    return any(batch_line_is_routable_subassembly(line, component, routings) for line in lines)


def exploded_batch_set_ids(db: Session, company_id: int, housing_part_id: int) -> set[int]:
    """Set parts a batch child explodes, including a set inside a multi-line group.

    A single-member set group names that set on the child header. A multi-line
    group leaves ``part_id`` null and still places the set's make lines on the
    child, so attach must treat the set's own routed steps as overlap too.
    A Batch line that is already a routable subassembly is not exploded, so its
    child leaves stay off this set.
    """
    bom = _active_bom(db, housing_part_id, company_id)
    if bom is None:
        return set()
    housing_lines = _lines(db, bom, company_id)
    parts = tenant_component_parts(db, [line.component_part_id for line in housing_lines], company_id)
    member_ids = [
        line.component_part_id
        for line in housing_lines
        if line.release_mode == "batch" and line.release_group and parts.get(line.component_part_id) is not None
    ]
    routings = released_routings_by_part(db, company_id, member_ids)
    grouped: "OrderedDict[Tuple[str, int], List[BOMItem]]" = OrderedDict()
    components_by_id: Dict[int, Part] = {}
    for line in housing_lines:
        if line.release_mode != "batch" or not line.release_group:
            continue
        component = parts.get(line.component_part_id)
        if component is None or dead_component_reason(component) is not None:
            continue
        grouped.setdefault((line.release_group, component.id), []).append(line)
        components_by_id[component.id] = component
    set_ids: set[int] = set()
    for (_group, component_id), lines in grouped.items():
        component = components_by_id[component_id]
        if batch_component_is_routable_subassembly(lines, component, routings):
            continue
        child_bom = _active_bom(db, component.id, company_id)
        if child_bom is None:
            continue
        child_lines = _lines(db, child_bom, company_id)
        make_lines = [child for child in child_lines if (child.item_type or "").lower() == "make"]
        if not make_lines:
            continue
        make_parts = tenant_component_parts(db, [child.component_part_id for child in make_lines], company_id)
        if any(dead_component_reason(make_parts.get(child.component_part_id)) is None for child in make_lines):
            set_ids.add(component.id)
    return set_ids


def preview_batch_release(
    db: Session, company_id: int, body: BatchReleasePreviewRequest
) -> BatchReleasePreviewResponse:
    attaching = attaching_existing_units(body.unit_work_order_ids)
    if not attaching and len(body.unit_numbers) != body.batch_quantity:
        raise HTTPException(
            status_code=422,
            detail="unit_numbers must contain exactly one label per unit in batch_quantity.",
        )

    part = (
        db.query(Part)
        .filter(Part.id == body.part_id, Part.company_id == company_id, Part.is_deleted == False)  # noqa: E712
        .first()
    )
    if part is None:
        raise HTTPException(status_code=404, detail="Part not found")

    bom = _active_bom(db, part.id, company_id)
    if bom is None:
        raise HTTPException(status_code=409, detail="This part has no active BOM to preview a batch release from.")

    warnings: List[BatchReleasePreviewWarning] = []
    housing_lines = _lines(db, bom, company_id)
    parts = tenant_component_parts(db, [line.component_part_id for line in housing_lines], company_id)

    group_defaults = _owned_group_work_centers(db, company_id, body.group_work_centers)

    groups: "OrderedDict[str, List[Tuple[BOMItem, Part]]]" = OrderedDict()
    for line in housing_lines:
        component = parts.get(line.component_part_id)
        reason = dead_component_reason(component)
        if reason is not None:
            if line.release_mode == "batch":
                _warn(
                    warnings,
                    "dead_component",
                    f"Batch line {line.item_number} names a component that is {reason.replace('_', ' ')}.",
                )
            continue
        if line.release_mode == "skip":
            continue
        if line.release_mode is None:
            item_type = (line.item_type or "").lower()
            sourcing = (line.sourcing or "").lower()
            if item_type == "make" or sourcing == "in_house":
                _warn(
                    warnings,
                    "unset_make_line",
                    f"Line {line.item_number} ({component.part_number}) is unset. "
                    "An unset line is not a batch child and not a skip.",
                )
            continue
        if line.release_mode != "batch" or not line.release_group:
            continue
        groups.setdefault(line.release_group, []).append((line, component))

    member_ids = {component.id for members in groups.values() for _, component in members}
    member_routings = released_routings_by_part(db, company_id, list(member_ids))
    set_boms: Dict[int, BOM] = {}
    exploded_set_ids: set[int] = set()
    routable_by_group: Dict[str, set[int]] = {}
    for group, members in groups.items():
        lines_by_component: Dict[int, List[BOMItem]] = {}
        components_in_group: Dict[int, Part] = {}
        for line, component in members:
            lines_by_component.setdefault(component.id, []).append(line)
            components_in_group[component.id] = component
            child_bom = _active_bom(db, component.id, company_id)
            if child_bom is not None:
                set_boms[component.id] = child_bom
        routable_ids = {
            component_id
            for component_id, lines in lines_by_component.items()
            if batch_component_is_routable_subassembly(lines, components_in_group[component_id], member_routings)
        }
        routable_by_group[group] = routable_ids
        for component_id in lines_by_component:
            if component_id in set_boms and component_id not in routable_ids:
                exploded_set_ids.add(component_id)

    set_lines_by_bom: Dict[int, List[BOMItem]] = {}
    set_part_ids: List[int] = []
    for component_id in exploded_set_ids:
        child_bom = set_boms[component_id]
        child_lines = _lines(db, child_bom, company_id)
        set_lines_by_bom[child_bom.id] = child_lines
        set_part_ids.extend(line.component_part_id for line in child_lines)
    set_parts = tenant_component_parts(db, set_part_ids, company_id)

    operation_part_ids = set(member_ids)
    for child_lines in set_lines_by_bom.values():
        for line in child_lines:
            if (line.item_type or "").lower() == "make":
                operation_part_ids.add(line.component_part_id)
    routings = released_routings_by_part(db, company_id, list(operation_part_ids) + [part.id])

    children: List[BatchReleasePreviewWorkOrder] = []
    for group, members in groups.items():
        # part id -> (part, quantity per unit, BOM-line work centers in line order)
        demand: "OrderedDict[int, Tuple[Part, float, List[Optional[int]]]]" = OrderedDict()
        set_part: Optional[Part] = None
        if len(members) == 1 and members[0][1].id in set_boms:
            set_part = members[0][1]

        for line, component in members:
            child_bom = set_boms.get(component.id)
            housing_per_unit = _per_unit(line.quantity, line.scrap_factor)
            if child_bom is None or component.id in routable_by_group[group]:
                if child_bom is None and component.part_type == PartType.ASSEMBLY:
                    _warn(
                        warnings,
                        "set_line_without_child_bom",
                        f"{component.part_number} is a set line with no active child BOM.",
                    )
                _add_demand(demand, component, housing_per_unit, line.work_center_id)
                continue
            make_lines = [
                child for child in set_lines_by_bom.get(child_bom.id, []) if (child.item_type or "").lower() == "make"
            ]
            if not make_lines:
                _warn(
                    warnings,
                    "set_line_without_child_bom",
                    f"{component.part_number} has an active BOM with no make lines to place on {group}.",
                )
                continue
            for child_line in make_lines:
                child_part = set_parts.get(child_line.component_part_id)
                if dead_component_reason(child_part) is not None:
                    _warn(
                        warnings,
                        "dead_component",
                        f"Set line {child_line.item_number} on {component.part_number} names a component that cannot be used.",
                    )
                    continue
                child_per_unit = housing_per_unit * _per_unit(child_line.quantity, child_line.scrap_factor)
                _add_demand(demand, child_part, child_per_unit, child_line.work_center_id)

        fallback_ids = {
            work_center_id
            for _, _, line_work_center_ids in demand.values()
            for work_center_id in line_work_center_ids
            if work_center_id is not None
        }
        if group in group_defaults:
            fallback_ids.add(group_defaults[group])
        fallback_centers = _centers_by_id(db, company_id, fallback_ids)

        operations: List[BatchReleasePreviewOperation] = []
        for component, per_unit, line_work_center_ids in demand.values():
            steps = _active_steps(routings.get(component.id))
            quantity = per_unit * body.batch_quantity
            if steps:
                step = steps[0]
                if len(steps) > 1:
                    extra = ", ".join(extra_step.name for extra_step in steps[1:])
                    _warn(
                        warnings,
                        "extra_routing_steps",
                        f"{component.part_number} has more than one routing step. "
                        f"The preview keeps {step.name} and leaves {extra}.",
                    )
                work_center = step.work_center
                operations.append(
                    BatchReleasePreviewOperation(
                        name=f"{component.part_number} - {step.name}",
                        part_number=component.part_number,
                        component_part_id=component.id,
                        component_quantity=quantity,
                        work_center_id=step.work_center_id,
                        work_center_name=work_center.name if work_center is not None else None,
                        sequence=_CHILD_SEQUENCE,
                    )
                )
                continue

            work_center = _fallback_work_center(
                component,
                group,
                line_work_center_ids,
                group_defaults,
                fallback_centers,
            )
            _warn(
                warnings,
                "synthesized_operation",
                f"{component.part_number} has no released routing. " f"The child operation uses {work_center.name}.",
            )
            operations.append(
                BatchReleasePreviewOperation(
                    name=_synthesized_operation_name(component),
                    part_number=component.part_number,
                    component_part_id=component.id,
                    component_quantity=quantity,
                    work_center_id=work_center.id,
                    work_center_name=work_center.name,
                    sequence=_CHILD_SEQUENCE,
                )
            )

        if not operations:
            _warn(warnings, "empty_group", f"Release group {group} has no lines that can become an operation.")

        children.append(
            BatchReleasePreviewWorkOrder(
                role="batch_child",
                release_group=group,
                part_id=set_part.id if set_part is not None else None,
                part_number=set_part.part_number if set_part is not None else None,
                quantity_ordered=float(body.batch_quantity),
                sequential_operations=False,
                unit_number=None,
                operations=operations,
            )
        )

    if attaching:
        attached = load_attachable_units(db, company_id, part.id, body.unit_work_order_ids or [], lock=False)
        component_ids = grouped_component_ids(children) | exploded_batch_set_ids(db, company_id, part.id)
        stripped = 0
        for work_order in attached:
            overlaps = overlapping_unit_operations(work_order, component_ids)
            assert_overlaps_removable(db, company_id, work_order, overlaps)
            stripped += len(overlaps)
        if stripped:
            _warn(
                warnings,
                "attach_strips_overlapping_operations",
                "Attached draft unit jobs still carry component steps the grouped children will perform. "
                "Create removes those unworked steps from each unit route.",
            )
        units = preview_units_from_existing(attached, part, component_ids)
    else:
        housing_steps = _active_steps(routings.get(part.id))
        if not housing_steps:
            _warn(
                warnings,
                "no_released_routing",
                f"{part.part_number} has no released routing, so each unit job has no operations.",
            )
        unit_operations = [
            BatchReleasePreviewOperation(
                name=step.name,
                part_number=part.part_number,
                component_part_id=None,
                component_quantity=None,
                work_center_id=step.work_center_id,
                work_center_name=step.work_center.name if step.work_center is not None else None,
                sequence=step.sequence,
            )
            for step in housing_steps
        ]
        units = [
            BatchReleasePreviewWorkOrder(
                role="unit",
                release_group=None,
                part_id=part.id,
                part_number=part.part_number,
                quantity_ordered=1,
                sequential_operations=True,
                unit_number=label,
                operations=unit_operations,
            )
            for label in body.unit_numbers
        ]

    return BatchReleasePreviewResponse(
        part_id=part.id,
        part_number=part.part_number,
        batch_quantity=body.batch_quantity,
        customer_po=body.customer_po,
        due_date=body.due_date,
        customer_name=body.customer_name,
        work_orders=children + units,
        warnings=warnings,
    )


def _add_demand(
    demand: "OrderedDict[int, Tuple[Part, float, List[Optional[int]]]]",
    part: Part,
    per_unit: float,
    work_center_id: Optional[int],
) -> None:
    if part.id in demand:
        existing_part, existing_qty, existing_wcs = demand[part.id]
        demand[part.id] = (existing_part, existing_qty + per_unit, existing_wcs + [work_center_id])
    else:
        demand[part.id] = (part, per_unit, [work_center_id])


def _synthesized_operation_name(part: Part) -> str:
    """``<PN> - <name>``, cut to ``work_order_operations.name``."""
    return f"{part.part_number} - {part.name}"[:_OPERATION_NAME_MAX]


def _owned_group_work_centers(db: Session, company_id: int, raw: Optional[Dict[str, int]]) -> Dict[str, int]:
    if not raw:
        return {}
    centers = _centers_by_id(db, company_id, set(raw.values()))
    missing = sorted({center_id for center_id in raw.values() if center_id not in centers})
    if missing:
        raise HTTPException(
            status_code=409,
            detail="A group default names a work center that is not in this company.",
        )
    return dict(raw)


def _centers_by_id(db: Session, company_id: int, center_ids: set) -> Dict[int, WorkCenter]:
    if not center_ids:
        return {}
    return {
        center.id: center
        for center in db.query(WorkCenter)
        .filter(WorkCenter.id.in_(center_ids), WorkCenter.company_id == company_id)
        .all()
    }


def _fallback_work_center(
    component: Part,
    group: str,
    line_work_center_ids: List[Optional[int]],
    group_defaults: Dict[str, int],
    centers: Dict[int, WorkCenter],
) -> WorkCenter:
    chosen_ids = []
    for line_work_center_id in line_work_center_ids:
        chosen_id = line_work_center_id or group_defaults.get(group)
        if chosen_id is None:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"{component.part_number} has no released routing and no work center. "
                    f"Set a work center on the BOM line, or a default for release group {group}."
                ),
            )
        chosen_ids.append(chosen_id)
    if len(set(chosen_ids)) > 1:
        raise HTTPException(
            status_code=409,
            detail=(
                f"{component.part_number} is on more than one line in release group {group} "
                "with different work centers. Use one work center for that part in the group."
            ),
        )
    chosen_id = chosen_ids[0]
    center = centers.get(chosen_id)
    if center is None:
        raise HTTPException(
            status_code=409,
            detail=f"{component.part_number} names a work center that is not in this company.",
        )
    return center
