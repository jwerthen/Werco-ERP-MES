from fastapi import APIRouter

from app.api.endpoints import (
    admin_settings,
    ai_learning,
    ai_usage,
    analytics,
    andon,
    api_tokens,
    audit,
    auth,
    bom,
    calibration,
    carrier_webhooks,
    comments,
    companies,
    consumables,
    continuous_improvement,
    copilot,
    custom_fields,
    customer_complaints,
    customer_pos,
    customers,
    dashboard_layouts,
    document_deliveries,
    documents,
    downtime,
    engineering_changes,
    errors,
    exports,
    fabrication_quote_ai,
    fabrication_quote_autoprice,
    fabrication_quote_catalog,
    fabrication_quote_commercial,
    fabrication_quote_intake,
    fabrication_quote_nesting,
    fabrication_quote_profiles,
    fabrication_quotes,
    first_day_checklist,
    flow_cockpit,
    hank,
    hank_intake,
    hank_operations,
    hank_preferences,
    hank_tasks,
    hank_teamwork,
    hank_watches,
    import_batches,
    import_templates,
    integrations,
    inventory,
    job_costing,
    labor_ai,
    laser_nests,
    maintenance,
    material_price_history,
    materials,
    mrp,
    notifications,
    oee,
    operational_events,
    operations_inbox,
    operator_certifications,
    part_change_log,
    part_same_as,
    parts,
    platform,
    po_upload,
    print_reports,
    process_sheets,
    production_calendar,
    purchasing,
    qms_standards,
    quality,
    quotes,
    receiving,
    reports,
    routing,
    runtime_metrics,
    scanner,
    scheduling,
    scheduling_flow,
    scrap_reasons,
    search,
    setup,
    shipping,
    shop_floor,
    shop_floor_change_suggestions,
    shop_floor_interlocks,
    spc,
    stock_piece,
    supplier_scorecards,
    system_health,
    tool_management,
    traceability,
    traceability_recall,
    user_workspaces,
    users,
    visitor_logs,
    work_centers,
    work_order_blockers,
    work_order_materials,
    work_order_templates,
    work_orders,
)

api_router = APIRouter()
api_router.include_router(consumables.router, prefix="/consumables", tags=["Consumables"])
api_router.include_router(document_deliveries.router, prefix="/document-deliveries", tags=["Document Deliveries"])
api_router.include_router(operations_inbox.router, prefix="/operations-inbox", tags=["Operations Inbox"])
api_router.include_router(hank.router, prefix="/hank", tags=["Hank"])
# Its own tag (not "Hank") so WERCO_MCP_READ_ONLY_DENY_TAGS can deny the intake UPLOADS -- and
# their source bytes -- to read-only API tokens without denying the rest of Hank. Changes no
# generated MCP tool name.
api_router.include_router(hank_intake.router, prefix="/hank", tags=["Hank Intake"])
api_router.include_router(hank_operations.router, prefix="/hank", tags=["Hank"])
api_router.include_router(hank_preferences.router, prefix="/hank", tags=["Hank"])
api_router.include_router(hank_tasks.router, prefix="/hank", tags=["Hank"])
api_router.include_router(hank_teamwork.router, prefix="/hank", tags=["Hank"])
api_router.include_router(hank_watches.router, prefix="/hank", tags=["Hank"])
api_router.include_router(user_workspaces.router, prefix="/user-workspaces", tags=["User Workspaces"])
# A person's own saved dashboard layout (presentation only; see dashboard_layout_service).
api_router.include_router(dashboard_layouts.router, prefix="/dashboard", tags=["Dashboard"])
# Personal first-day / first-shift checklist (see first_day_checklist_service).
api_router.include_router(first_day_checklist.router, prefix="/first-day-checklist", tags=["First Day Checklist"])

api_router.include_router(auth.router, prefix="/auth", tags=["Authentication"])
api_router.include_router(ai_learning.router, prefix="/ai", tags=["AI Learning"])
api_router.include_router(ai_usage.router, prefix="/ai-usage", tags=["AI Usage"])
api_router.include_router(copilot.router, prefix="/copilot", tags=["Werco Copilot"])
api_router.include_router(work_centers.router, prefix="/work-centers", tags=["Work Centers"])
api_router.include_router(parts.router, prefix="/parts", tags=["Parts"])
# The part change log: /parts/{part_id}/change-log and /part-change-log/... (migration 142).
api_router.include_router(part_change_log.router, tags=["Part Change Log"])
# Same-as groups (migration 145): /parts/{part_id}/same-as, its candidates and the unlink verb.
api_router.include_router(part_same_as.router, prefix="/parts", tags=["Part Same-As"])
api_router.include_router(materials.router, prefix="/materials", tags=["Materials & Supplies"])
api_router.include_router(bom.router, prefix="/bom", tags=["Bill of Materials"])
api_router.include_router(traceability_recall.bom_router, prefix="/bom", tags=["Bill of Materials"])
api_router.include_router(routing.router, prefix="/routing", tags=["Routing"])
api_router.include_router(process_sheets.router, prefix="/process-sheets", tags=["Process Sheets"])
api_router.include_router(stock_piece.router, prefix="/inventory", tags=["Inventory"])
api_router.include_router(inventory.router, prefix="/inventory", tags=["Inventory"])
api_router.include_router(mrp.router, prefix="/mrp", tags=["Material Requirements Planning"])
api_router.include_router(quality.router, prefix="/quality", tags=["Quality Management"])
# Sibling router under the same /quality prefix (quality.py is crowded with NCR/CAR/FAI).
api_router.include_router(scrap_reasons.router, prefix="/quality", tags=["Quality Management"])
api_router.include_router(custom_fields.router, prefix="/custom-fields", tags=["Custom Fields"])
# Register literal customer-PO and Flow Cockpit reads before work_orders' /{work_order_id} route.
api_router.include_router(customer_pos.router, prefix="/work-orders", tags=["Work Orders"])
api_router.include_router(flow_cockpit.router, prefix="/work-orders", tags=["Work Orders"])
api_router.include_router(work_orders.router, prefix="/work-orders", tags=["Work Orders"])
# Sibling router under the same /work-orders prefix (work_orders.py is >4k lines and
# already owns completion/laser-nest/import). Every path here has a LITERAL middle
# segment, so no route above can shadow it. Mirrors the scrap_reasons/quality precedent.
api_router.include_router(work_order_materials.router, prefix="/work-orders", tags=["Work Order Materials"])
# Comments with @mentions and record watchers (/comments, /watchers). No prefix: the router owns
# both top-level paths. v1 enables work orders only (comment_service.COMMENTABLE_TYPES).
api_router.include_router(comments.router, tags=["Comments"])
api_router.include_router(laser_nests.router, prefix="/laser-nests", tags=["Laser Nests"])
api_router.include_router(work_order_blockers.router, prefix="/work-order-blockers", tags=["Work Order Blockers"])
# A named catalog of jobs the shop re-runs. Its own prefix rather than a sibling under
# /work-orders because a template is not a work order: nothing on the shop floor reads
# this table, and "use template" only ever asks the duplicate service for a new DRAFT.
api_router.include_router(work_order_templates.router, prefix="/work-order-templates", tags=["Work Order Templates"])
api_router.include_router(shop_floor.router, prefix="/shop-floor", tags=["Shop Floor"])
api_router.include_router(shop_floor_interlocks.shop_floor_router, prefix="/shop-floor", tags=["Shop Floor"])
# One-tap Andon raise/list under /shop-floor so a badge-minted kiosk token can call it.
api_router.include_router(andon.router, prefix="/shop-floor", tags=["Shop Floor"])
# PR 5a: the kiosk's floor-suggestion door into the part change log. Under /shop-floor so the crew
# station's badge token (path-fenced to /shop-floor) reaches it; the writer is part_change_service.
api_router.include_router(shop_floor_change_suggestions.router, prefix="/shop-floor", tags=["Shop Floor"])
# Kiosk alias: badge-scoped tokens are path-fenced to /shop-floor.
api_router.include_router(first_day_checklist.shop_floor_router, prefix="/shop-floor", tags=["Shop Floor"])
api_router.include_router(labor_ai.router, prefix="/labor-ai", tags=["Labor AI"])
api_router.include_router(purchasing.router, prefix="/purchasing", tags=["Purchasing"])
api_router.include_router(material_price_history.router, prefix="/purchasing", tags=["Purchasing"])
api_router.include_router(scheduling.router, prefix="/scheduling", tags=["Scheduling"])
api_router.include_router(scheduling_flow.router, prefix="/scheduling", tags=["Scheduling"])
api_router.include_router(documents.router, prefix="/documents", tags=["Documents"])
api_router.include_router(reports.router, prefix="/reports", tags=["Reports"])
api_router.include_router(shipping.router, prefix="/shipping", tags=["Shipping"])
api_router.include_router(quotes.router, prefix="/quotes", tags=["Quotes"])
api_router.include_router(
    fabrication_quote_commercial.router, prefix="/fabrication-quotes", tags=["Fabrication Quoting"]
)
api_router.include_router(fabrication_quotes.router, prefix="/fabrication-quotes", tags=["Fabrication Quoting"])
api_router.include_router(fabrication_quote_intake.router, prefix="/fabrication-quotes", tags=["Fabrication Quoting"])
api_router.include_router(fabrication_quote_ai.router, prefix="/fabrication-quotes", tags=["Fabrication Quoting"])
api_router.include_router(
    fabrication_quote_autoprice.router, prefix="/fabrication-quotes", tags=["Fabrication Quoting"]
)
api_router.include_router(fabrication_quote_nesting.router, prefix="/fabrication-quotes", tags=["Fabrication Quoting"])
api_router.include_router(
    fabrication_quote_profiles.router, prefix="/fabrication-quote-profiles", tags=["Fabrication Quoting"]
)
api_router.include_router(
    fabrication_quote_catalog.router, prefix="/fabrication-quote-catalog", tags=["Fabrication Quoting"]
)
api_router.include_router(users.router, prefix="/users", tags=["Users"])
api_router.include_router(api_tokens.router, prefix="/api-tokens", tags=["API Tokens"])
api_router.include_router(customers.router, prefix="/customers", tags=["Customers"])
api_router.include_router(calibration.router, prefix="/calibration", tags=["Calibration"])
api_router.include_router(shop_floor_interlocks.calibration_router, prefix="/calibration", tags=["Calibration"])
api_router.include_router(scanner.router, prefix="/scanner", tags=["Scanner"])
api_router.include_router(traceability.router, prefix="/traceability", tags=["Traceability"])
api_router.include_router(traceability_recall.traceability_router, prefix="/traceability", tags=["Traceability"])
api_router.include_router(audit.router, prefix="/audit", tags=["Audit"])
api_router.include_router(admin_settings.router, prefix="/admin/settings", tags=["Admin Settings"])
api_router.include_router(system_health.router, prefix="/admin", tags=["Admin Settings"])
api_router.include_router(integrations.router, prefix="/admin/settings", tags=["Carrier Integrations"])
api_router.include_router(carrier_webhooks.router, prefix="/webhooks", tags=["Carrier Webhooks"])
api_router.include_router(receiving.router, prefix="/receiving", tags=["Receiving & Inspection"])
api_router.include_router(po_upload.router, prefix="/po-upload", tags=["PO Upload"])
api_router.include_router(analytics.router, prefix="/analytics", tags=["Analytics & BI"])
api_router.include_router(search.router, prefix="/search", tags=["Global Search"])
api_router.include_router(exports.router, prefix="/exports", tags=["Data Export"])
api_router.include_router(import_templates.router, prefix="/import", tags=["Import Kit"])
api_router.include_router(import_batches.router, prefix="/import/batches", tags=["Import Batches"])
api_router.include_router(print_reports.router, prefix="/print", tags=["Print Reports"])
api_router.include_router(oee.router, prefix="/oee", tags=["OEE Tracking"])
api_router.include_router(production_calendar.router, prefix="/production-calendar", tags=["Production Calendar"])
api_router.include_router(operational_events.router, prefix="/operational-events", tags=["Operational Events"])
api_router.include_router(downtime.router, prefix="/downtime", tags=["Downtime Tracking"])
api_router.include_router(job_costing.router, prefix="/job-costs", tags=["Job Costing"])
api_router.include_router(tool_management.router, prefix="/tool-management", tags=["Tool & Fixture Management"])
api_router.include_router(maintenance.router, prefix="/maintenance", tags=["Preventive Maintenance"])
api_router.include_router(operator_certifications.router, prefix="/certifications", tags=["Operator Certifications"])
api_router.include_router(engineering_changes.router, prefix="/eco", tags=["Engineering Change Orders"])
api_router.include_router(spc.router, prefix="/spc", tags=["Statistical Process Control"])
api_router.include_router(customer_complaints.router, prefix="/complaints", tags=["Customer Complaints & RMA"])
api_router.include_router(supplier_scorecards.router, prefix="/supplier-scorecards", tags=["Supplier Scorecards"])
api_router.include_router(qms_standards.router, prefix="/qms-standards", tags=["QMS Standards & Audit Readiness"])
api_router.include_router(companies.router, prefix="/companies", tags=["Company Management"])
api_router.include_router(platform.router, prefix="/platform", tags=["Platform Administration"])
api_router.include_router(setup.router, prefix="/setup", tags=["Setup & Readiness"])
api_router.include_router(notifications.router, prefix="/notifications", tags=["Notifications"])
api_router.include_router(visitor_logs.router, prefix="/visitor-logs", tags=["Visitor Logs"])
api_router.include_router(errors.router, tags=["Error Logging"])

api_router.include_router(runtime_metrics.router, prefix="/runtime-metrics", tags=["Browser Performance"])
api_router.include_router(
    continuous_improvement.router, prefix="/continuous-improvement", tags=["Continuous Improvement"]
)
