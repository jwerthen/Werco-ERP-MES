"""OpenAPI document -> generated MCP tool catalog.

Pure: no app imports beyond ``app.mcp.naming``, no I/O, no database -- it takes the
dict ``app.openapi()`` returns and nothing else, so it is unit-testable in isolation
and ``python -m app.mcp --print-catalog`` can run without a DATABASE_URL.

WHY OpenAPI is the catalog (brief rule 3): the same document the SPA's Swagger page
renders is the ground truth of what the API does, so a hand-maintained list of ~700
tool names could only ever be stale. The catalog records, per tool, everything the
executor needs to turn a flat MCP argument object back into a real HTTP request
(path/query locations, the body content type, which properties belong to the body and
under what field name, which multipart fields are files). It never decides who may
call what: the route it dispatches to is the RBAC/tenancy/audit boundary.
"""

from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any, Dict, FrozenSet, Iterable, List, Mapping, Optional, Sequence, Set, Tuple

from app.mcp.naming import assign_tool_names, function_name_from_operation_id

# Tags whose operations are session plumbing or machine-to-machine surfaces, not user
# actions: identity comes from the JWT (Authentication), carriers speak HMAC (Carrier
# Webhooks), the browser error beacon is unauthenticated (Error Logging / its router-
# level "errors" tag), and WebSocket routes never appear in OpenAPI but are listed so
# the exclusion set is complete on paper. Everything else with a ``security`` block is
# in -- Data Export, Users, Audit, Platform Administration included: their own
# ``require_role`` gates and audit rows are the control, not the catalog.
EXCLUDED_TAGS: FrozenSet[str] = frozenset(
    {"Authentication", "Carrier Webhooks", "Error Logging", "errors", "WebSocket", "Import Batches"}
)

# Secured operations that are deliberately NOT tools and have no convenience twin: the
# two Excel-cutover loaders (``migration_import_service``). They record a PAST system's
# state rather than perform a user action -- the work-order loader mints work orders
# RELEASED / IN_PROGRESS with operations READY / COMPLETE on no labor evidence, the PO
# loader mints purchase orders SENT -- which is exactly the side door around "create
# lands DRAFT, release is explicit" (brief rule 5) and "never fake shop-floor time"
# (rule 8) that the convenience tools exist to close. They stay an Import Center
# action for an admin at cutover (docs/EXCEL_MIGRATION_RUNBOOK.md).
#
# And AI Accept & apply. Owner ruling 3 (2026-11-05): nothing AI-driven executes without
# a NAMED PERSON clicking Accept, so running a recommendation's action is a person's click
# in the app, never an agent's tool call (the route also refuses API tokens). Agents keep
# the record-only accept, dismiss and snooze tools.
#
# And the two customer export-control WRITES (Claude-plugin brief P0.3; compliance review
# P0, finding 2). Marking or un-marking a customer controlled decides what an outside AI
# connector is shown, and the owner's rule is "an Admin does it, signed in to the app". The
# routes refuse API tokens, but a person's own access JWT (the stdio bridge's email /
# password, or the HTTP door) would still reach them through a tool call -- so an agent,
# possibly following text injected through ERP data, could switch control OFF and the
# connector would get that customer's records unredacted from the next request on. Not
# tools, ever. Reading a customer's standing stays a tool.
#
# And the four company egress kill-switch WRITES (lead decision, Claude-plugin brief build
# 2026-11-15: an egress switch is a person's judgment). ``allow_ai_egress`` also opens or
# closes every AI-external connector, and the SMS / carrier / label-print switches decide
# what customer data leaves the CUI boundary. The routes refuse every API token
# (``app.core.credentials.API_TOKEN_EGRESS_SWITCH``), and for the same reason as the
# export-control writes -- a person's own JWT would still reach them through a tool call --
# none is a tool. The shipping and print profile PUTs are the only writers of their
# switches, so the whole route is out; their GETs stay tools. Named on their own so the
# credential tests walk exactly these routes (every one refuses an API token 403).
EGRESS_SWITCH_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/v1/companies/me/ai-egress"),
        ("PUT", "/api/v1/companies/me/sms-egress"),
        ("PUT", "/api/v1/admin/settings/shipping-profile"),
        ("PUT", "/api/v1/receiving/print-profile"),
    }
)

# And the badge-sign-on credential writes (AS9100D 8.5.2): setting, clearing or unlocking a
# user's floor PIN and turning the company's "require a PIN for Employee ID sign-in" policy on or off. Credential
# administration is a person's act: the routes refuse every API token
# (``app.core.credentials.API_TOKEN_FLOOR_PIN_ADMIN``), and a person's own JWT would still reach
# them through a tool call -- an agent handling a PIN, or switching the sign-on policy -- so none
# is a tool. Reading a user's PIN state (``has_floor_pin`` on the user record) and the company's
# policy stays a tool. Named on their own so the credential tests walk exactly these routes.
FLOOR_PIN_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/v1/users/{user_id}/floor-pin"),
        ("DELETE", "/api/v1/users/{user_id}/floor-pin"),
        ("POST", "/api/v1/users/{user_id}/floor-pin/unlock"),
        ("PUT", "/api/v1/companies/me/floor-pin-policy"),
    }
)

# Per-company feature-flag writes. The GET stays a tool.
FEATURE_FLAG_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/v1/companies/me/feature-flags/{flag_key}"),
    }
)

# And the self-service password change (``POST /users/change-password``): changing a password is a
# person's act in their own session. The route refuses every credential that is not an interactive
# person (``app.core.credentials.PASSWORD_CHANGE_PEOPLE_ONLY``) -- API tokens and badge / station
# tokens -- and a person's own JWT would still reach it through a tool call (an agent, possibly
# following text injected through ERP data, changing the person's password and locking them out),
# so it is not a tool. Named on its own so the credential tests walk exactly this route.
PASSWORD_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/users/change-password"),
    }
)

# And restricted document viewing (AS9100D 7.5.3.1 / 7.5.3.2, migration 131): granting or revoking
# a user's export authorization -- the only thing that opens an export_controlled document -- and
# changing a document's access level. Both are a person's judgment about who may open controlled
# data: the routes refuse every API token (``app.core.credentials.API_TOKEN_EXPORT_AUTHORIZATION`` /
# ``API_TOKEN_DOCUMENT_ACCESS_LEVEL``), and, as with the egress switches, a person's own JWT would
# still reach them through a tool call -- an agent granting itself export access, or lowering an
# export-controlled drawing to standard -- so neither is a tool. Reading a user's authorization
# (the user record), a document's level and the access review stay tools. Named on their own so
# the credential tests walk exactly these routes.
DOCUMENT_ACCESS_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/v1/users/{user_id}/export-authorization"),
        ("POST", "/api/v1/documents/{document_id}/access-level"),
    }
)

# And engineering authorization (migration 140, plan decision D17): granting or revoking a user's
# per-user Engineering grant -- which widens part revisions, ECO writes and document upload past
# the user's role -- is a person's judgment about who may change the engineering record. The route
# refuses every API token (``app.core.credentials.API_TOKEN_ENGINEERING_AUTHORIZATION``), and a
# person's own JWT would still reach it through a tool call -- an agent granting engineering to
# itself or another user -- so it is not a tool. Reading the grant (the user record) stays a tool.
# Named on its own so the credential tests walk exactly this route.
ENGINEERING_AUTHORIZATION_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/v1/users/{user_id}/engineering-authorization"),
    }
)

# And the comment / watcher WRITES (owner decision for work-order comments, 2026-11-16): a
# comment is a person's own words and a watch a person's own preference. The routes refuse every
# API token (``app.core.credentials.API_TOKEN_COMMENT_WRITE``), and a person's own JWT would still
# reach them through a tool call -- an agent posting words in a person's name -- so none is a
# tool. The reads (the thread, the watch state, mention search) stay tools. Named on their own so
# the credential tests walk exactly these routes.
COMMENT_WRITE_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/comments"),
        ("PATCH", "/api/v1/comments/{comment_id}"),
        ("DELETE", "/api/v1/comments/{comment_id}"),
        ("POST", "/api/v1/watchers"),
        ("DELETE", "/api/v1/watchers"),
    }
)

# And the in-process inspection sign-off (AS9100D 8.6): recording that an inspection was
# performed is a person's judgment, like an FAI final disposition. The route refuses every API
# token (``app.core.credentials.API_TOKEN_INSPECTION_SIGN_OFF``), and a person's own JWT would
# still reach it through a tool call -- an agent signing an inspection nobody did -- so it is not
# a tool. The operation reads (``requires_inspection`` / ``inspection_complete``) stay tools.
# Named on its own so the credential tests walk exactly this route.
INSPECTION_SIGN_OFF_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/shop-floor/operations/{operation_id}/inspection"),
    }
)

# And the labor judgments (Labor Review, 2026-11-23): approving a time entry, clearing its
# approval, and setting another person's clock-out are a person's judgment at the desk. The
# routes refuse every API token (``app.services.labor_review_service.LABOR_JUDGMENT_API_TOKEN_DETAIL``)
# and every kiosk badge, and a person's own JWT would still reach them through a tool call, so
# none is a tool. The list read ``GET /shop-floor/time-entries`` stays a tool. Named on their
# own so the credential tests walk exactly these routes.
LABOR_JUDGMENT_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/shop-floor/time-entries/{time_entry_id}/approve"),
        ("POST", "/api/v1/shop-floor/time-entries/{time_entry_id}/unapprove"),
        ("POST", "/api/v1/shop-floor/time-entries/{time_entry_id}/set-clock-out"),
        # Bulk approve (Labor AI, 2026-12-05): the same judgment, up to 200 entries per call.
        ("POST", "/api/v1/shop-floor/time-entries/bulk-approve"),
    }
)

# --- labor AI / labor judgments (P2 region) ---
# And Labor AI's controls (owner ruling 2026-12-05): the settings write decides what a system
# actor may do to everyone's labor on its own, and Run now makes it act immediately. Both are an
# Admin's judgment in the app; both routes refuse every API token
# (``app.core.credentials.API_TOKEN_LABOR_AI_SETTINGS``). The reads (settings, preview, summary,
# learned standards) stay tools.
LABOR_AI_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("PUT", "/api/v1/labor-ai/settings"),
        ("POST", "/api/v1/labor-ai/run"),
    }
)
# --- end labor AI region ---

# --- clock prompts (P3 region) ---
# And the clock-prompt answer (Labor AI spec 5.2): "still working" / "I already stopped" is the
# operator's own statement about their own clock. The route refuses every API token
# (``app.core.credentials.API_TOKEN_CLOCK_PROMPT``), and a person's own JWT would still reach it
# through a tool call -- an agent telling Labor AI a person already went home -- so it is not a
# tool. The prompts themselves ride ``GET /shop-floor/my-active-job``, which stays a tool.
CLOCK_PROMPT_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/shop-floor/clock-prompts/{time_entry_id}/answer"),
    }
)
# --- end clock prompts region ---

# And the routing changes on a released work order (owner decision 2026-11-25): skipping a
# step, restoring a skipped one and resequencing steps. Each is a person's judgment about a job
# already on the floor, and each stores the person's typed reason as REQUIRED audit evidence.
# The routes refuse every API token (``app.core.credentials.API_TOKEN_ROUTING_CHANGE``), and a
# person's own JWT would still reach them through a tool call -- an agent skipping a released
# job's inspection step, with a "reason" it wrote itself -- so none is a tool. Adding a step
# stays a tool through the ``add_operation`` convenience tool, which refuses a work order that
# is not a DRAFT; the generated operation update keeps its work-center move (the dispatch
# board's door) but not ``change_reason`` (``WITHHELD_BODY_FIELDS``). Named on their own so the
# credential tests walk exactly these routes.
ROUTING_CHANGE_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/work-orders/operations/{operation_id}/skip"),
        ("POST", "/api/v1/work-orders/operations/{operation_id}/unskip"),
        ("POST", "/api/v1/work-orders/{work_order_id}/operations/resequence"),
    }
)

# And changing the part a work order builds (one job, or up to 500 in one all-or-nothing batch with
# a dry-run preview): it re-points the job at another part and BOM, optionally replaces its steps
# with the new part's routing, and stores the person's typed reason as REQUIRED audit evidence. Like
# a routing change it is a person's judgment: the routes refuse every API token
# (``app.core.credentials.API_TOKEN_WORK_ORDER_PART_CHANGE``, the dry run included), and a person's own JWT
# would still reach them through a tool call with a reason the agent wrote itself, so neither is a
# tool. Named on their own so the credential tests walk exactly these routes.
PART_CHANGE_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/work-orders/{work_order_id}/change-part"),
        ("POST", "/api/v1/work-orders/bulk-change-part"),
    }
)

# And replacing a laser nest (migration 138), on a work order or inside a template: a new nest
# PDF published as the next revision of a shared drawing, a program change for the runs still to
# cut, and a typed reason that is REQUIRED audit evidence -- a person's judgment. The routes refuse
# every API token (``app.core.credentials.API_TOKEN_NEST_REPLACE``), and a person's own JWT would
# still reach them through a tool call, with a "reason" the agent wrote itself. Both are multipart
# uploads besides. The change-record reads (``GET /laser-nests/revisions``,
# ``GET /laser-nests/{laser_nest_id}/revisions``, ``GET /work-order-templates/{template_id}/nests``)
# stay tools. Named on their own so the credential tests walk exactly these routes.
LASER_NEST_REPLACE_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/laser-nests/{laser_nest_id}/replace"),
        ("POST", "/api/v1/work-order-templates/{template_id}/nests/{nest_key}/replace"),
    }
)

# And the part change log writes (unit change log PR 4a, migration 142): recording a change against
# a part (or from a line of its BOM, with an optional component revision bump -- PR 4c), editing it, responding to or deciding a floor suggestion, marking one implemented,
# verifying a change on a unit, withdrawing, superseding, re-confirming and carrying a change to the
# same-as parts (PR 10b) are each a person's judgment, attributed
# to that person. Every route refuses every API token (``app.core.credentials.API_TOKEN_PART_CHANGE``),
# and a person's own JWT would still reach them through a tool call -- an agent recording a deviation
# or a verification nobody made -- so none is a tool. The reads (a part's change log, the
# company-wide log, one entry with its events) stay tools under the ``Part Change Log`` tag, and are
# deliberately NOT on the AI-external allowlist (entry text carries dimensions). Named on their own
# so the credential tests walk exactly these routes.
PART_CHANGE_JUDGMENT_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/part-change-log"),
        # PR 4c: an engineering change recorded from a BOM line, optionally bumping the line's component.
        ("POST", "/api/v1/parts/{part_id}/change-log"),
        ("PATCH", "/api/v1/part-change-log/{entry_id}"),
        ("POST", "/api/v1/part-change-log/{entry_id}/respond"),
        ("POST", "/api/v1/part-change-log/{entry_id}/implemented"),
        ("POST", "/api/v1/part-change-log/{entry_id}/verify"),
        ("POST", "/api/v1/part-change-log/{entry_id}/withdraw"),
        ("POST", "/api/v1/part-change-log/{entry_id}/supersede"),
        # PR 7b: answering a change carried forward to a new customer revision (still needed / obsolete).
        ("POST", "/api/v1/part-change-log/{entry_id}/reconfirm"),
        # PR 10b: carrying a recorded change to the same-as parts -- a person's judgment of which unit
        # builds each sibling, with a required reason; each copy is attributed to that person.
        ("POST", "/api/v1/part-change-log/{entry_id}/carry"),
    }
)

# And the BOM-revision verbs (unit change log PR 7b, D18; PR 9): starting a new customer revision
# of a part (a revision bump, a copy of its BOM to a draft at the new label, its open changes sent
# back for re-confirmation), copying a part's active BOM to a draft at its current revision (no
# bump) and making a BOM revision the one the part builds from. Each is a person's judgment about
# what the shop builds; every route refuses every API token
# (``app.core.credentials.API_TOKEN_BOM_REVISION``), and a person's own JWT would still reach them
# through a tool call, so none is a tool. Named on their own so the credential tests walk exactly
# these routes.
BOM_REVISION_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/parts/{part_id}/customer-revision"),
        ("POST", "/api/v1/parts/{part_id}/bom-revision-copy"),
        ("POST", "/api/v1/bom/{bom_id}/activate"),
    }
)

# And the same-as verbs (unit change log PR 10a, migration 145): linking two parts as the identical
# physical item, and unlinking one, is a person's assertion with their reason (owner decision Q1,
# 2026-12-11). Both routes refuse every API token (``app.core.credentials.API_TOKEN_PART_SAME_AS``),
# and a person's own JWT would still reach them through a tool call -- an agent asserting two parts
# are one item nobody looked at -- so neither is a tool. The two reads (the group, the candidate
# hints) stay tools under the ``Part Same-As`` tag. Named on their own so the credential tests walk
# exactly these routes.
PART_SAME_AS_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/parts/{part_id}/same-as"),
        ("POST", "/api/v1/parts/{part_id}/same-as/unlink"),
    }
)

# And the change-log workbook import (PR 4d): loading the retired unit change log workbook creates
# unit parts and BOM lines and records change-log entries attributed to the people the importer maps
# initials to -- a person's judgment, Admin / Manager only. Both routes refuse every API token
# (``API_TOKEN_PART_CHANGE``), and the preview goes with its commit (it exists only to feed one) and
# is a multipart upload besides. The sheet export (``GET /parts/{part_id}/change-log/export``) stays a
# tool (read-only and AI-external tokens are refused the file by ``log_export``).
PART_CHANGE_IMPORT_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/part-change-log/import/preview"),
        ("POST", "/api/v1/part-change-log/import/commit"),
    }
)

# And the kiosk's floor-suggestion door (PR 5a): a suggestion is a person's own words, raised at the
# kiosk by the person signed in or by the badge just scanned. The route refuses every API token
# (``API_TOKEN_PART_CHANGE``), and the exclusion closes the door a person's own JWT would leave open.
PART_CHANGE_FLOOR_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/shop-floor/operations/{operation_id}/change-suggestions"),
        # Its photo (PR 5c) goes with it: a multipart upload that exists only to feed one suggestion.
        ("POST", "/api/v1/shop-floor/operations/{operation_id}/change-suggestions/photo"),
        # PR 8: the kiosk's own-suggestions read -- a person's own words and the office's answers to
        # them. Every API token is refused 403 at the route; a person's JWT through the MCP door is
        # what this exclusion closes.
        ("GET", "/api/v1/shop-floor/my-change-suggestions"),
    }
)

# And the laser nest parts backfill (PR 6c): re-reading stored nest PDFs and recording which parts a
# planner accepted is a person's judgment. Both routes refuse every API token and crew-station badge
# (``operation_action_gates.API_TOKEN_NEST_PART_BACKFILL``); a person's own JWT would still reach the
# commit through a tool call -- an agent confirming links nobody reviewed -- and the preview goes with
# its commit (it exists only to feed one). The matcher read (``POST /laser-nests/parts/match``) stays
# a tool. Named on their own so the credential tests walk exactly these routes.
LASER_NEST_PART_BACKFILL_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/laser-nests/parts/backfill/preview"),
        ("POST", "/api/v1/laser-nests/parts/backfill/commit"),
        ("POST", "/api/v1/laser-nests/parts/backfill/commit-unit"),
    }
)

# And the AI fallback read of a nest PDF with no text layer (PR 6d): sending a company PDF to the
# model is an explicit action by a person signed in as themselves (both routes refuse every API token
# and crew-station badge, ``operation_action_gates.API_TOKEN_NEST_PART_AI_READ``), and its only use
# is to feed a commit a person reviews. A person's own JWT would otherwise let an agent spend AI calls
# on company documents nobody asked to send.
LASER_NEST_PART_AI_READ_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/laser-nests/parts/ai-read"),
        ("POST", "/api/v1/laser-nests/{laser_nest_id}/parts/ai-read"),
    }
)

# Tagging a nest's assembly and linking a standalone nest job to a parent are
# office judgments. Both routes refuse every API token.
LASER_NEST_UNIT_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("POST", "/api/v1/laser-nests/{laser_nest_id}/unit"),
        ("POST", "/api/v1/work-orders/{work_order_id}/link-parent"),
    }
)

# Body fields a generated tool does NOT take, by route: dropped from its ``inputSchema`` (so the
# strict schema refuses the argument) and from what the executor forwards. ``change_reason`` on
# the operation update is the reason a PERSON gives for editing a step's content on a released
# work order (REQUIRED audit evidence). Without it the route answers 422 to a content edit on a
# released job, while the reason-free uses stay open to an agent: a work-center move (the
# dispatch board), a DRAFT edit, and the count / status fields with their own rules.
WITHHELD_BODY_FIELDS: Mapping[Tuple[str, str], FrozenSet[str]] = {
    ("PUT", "/api/v1/work-orders/operations/{operation_id}"): frozenset({"change_reason"}),
}

# And the Approved Supplier List writes (AS9100D 8.4): recording a supplier-approval
# decision and loading the controlled QL 7.4 list are a named person's judgment, so they
# are app actions only (the routes also refuse API tokens). The import preview goes with
# its commit -- it exists only to feed one. Agents keep the reads: the re-evaluation-due
# list and the supplier-approval check.
EXCLUDED_OPERATIONS: FrozenSet[Tuple[str, str]] = (
    frozenset(
        {
            ("POST", "/api/v1/work-orders/import"),
            ("POST", "/api/v1/purchasing/purchase-orders/import"),
            ("POST", "/api/v1/ai/recommendations/{recommendation_id}/apply"),
            ("POST", "/api/v1/customers/{customer_id}/contracts"),
            ("PUT", "/api/v1/customers/{customer_id}/contracts/{contract_id}"),
            ("PUT", "/api/v1/purchasing/vendors/{vendor_id}/approval"),
            ("POST", "/api/v1/purchasing/vendors/asl-import/preview"),
            ("POST", "/api/v1/purchasing/vendors/asl-import/commit"),
            # The legacy approved_supplier_list writes (read-only history since migration 123; the
            # ASL lives on the vendor record): an approval an agent recorded there would contradict
            # the vendor's own status, and nothing reads it. The two reads stay tools.
            ("POST", "/api/v1/supplier-scorecards/approved-suppliers/"),
            ("PUT", "/api/v1/supplier-scorecards/approved-suppliers/{asl_id}"),
            # Bulk release (up to 50 DRAFT work orders in one call) is an app action. The
            # convenience tool ``release_work_order`` stays the agent's ONLY release door: one
            # job per call, release being the authorization step and the record of who put
            # work on the floor. Excluded rather than shadowed, because no convenience tool
            # calls this route.
            ("POST", "/api/v1/work-orders/bulk-release"),
            # Bulk cancel and archive of stale drafts are app actions. One job at a
            # time stays available through the existing update and delete tools.
            ("POST", "/api/v1/work-orders/bulk-cancel"),
            ("POST", "/api/v1/work-orders/bulk-archive"),
            # Issuing a Certificate of Conformance states that the shipped parts conform, and
            # over open quality items it accepts them with a reason: a named person's quality
            # judgment (shipping/2). The route refuses every API token
            # (``shipment_release_service.API_TOKEN_COC_ISSUE``); a person's own JWT would
            # still reach it through a tool call. Reading and downloading the certificate stay
            # tools.
            ("POST", "/api/v1/shipping/{shipment_id}/coc"),
        }
    )
    | EGRESS_SWITCH_OPERATIONS
    | FLOOR_PIN_OPERATIONS
    | FEATURE_FLAG_OPERATIONS
    | PASSWORD_OPERATIONS
    | DOCUMENT_ACCESS_OPERATIONS
    | ENGINEERING_AUTHORIZATION_OPERATIONS
    | COMMENT_WRITE_OPERATIONS
    | INSPECTION_SIGN_OFF_OPERATIONS
    | LABOR_JUDGMENT_OPERATIONS
    | LABOR_AI_OPERATIONS
    | CLOCK_PROMPT_OPERATIONS
    | ROUTING_CHANGE_OPERATIONS
    | PART_CHANGE_OPERATIONS
    | LASER_NEST_REPLACE_OPERATIONS
    | PART_CHANGE_JUDGMENT_OPERATIONS
    | PART_CHANGE_IMPORT_OPERATIONS
    | PART_CHANGE_FLOOR_OPERATIONS
    | BOM_REVISION_OPERATIONS
    | PART_SAME_AS_OPERATIONS
    | LASER_NEST_PART_BACKFILL_OPERATIONS
    | LASER_NEST_PART_AI_READ_OPERATIONS
    | LASER_NEST_UNIT_OPERATIONS
)

# Every operation in the document that declares NO ``security`` block, BY NAME. None
# is a user action: health probes, credential exchanges, station PIN logins, the public
# claim/registration forms, the unauthenticated browser error beacon, the HMAC-verified
# carrier webhook. ``iter_secured_operations`` skips unsecured routes silently, and this
# list is what turns that silence into an explicit exclusion: ``unaccounted_operations``
# (the CI coverage guard) reports any unsecured route NOT named here, so a new router
# that forgets its ``security`` dependency -- even under an existing tag -- fails CI
# instead of quietly never becoming a tool. Adding a public route means naming it here.
PUBLIC_OPERATIONS: FrozenSet[Tuple[str, str]] = frozenset(
    {
        ("GET", "/health"),
        ("GET", "/health/live"),
        ("GET", "/health/ready"),
        ("GET", "/health/detailed"),
        ("POST", "/api/v1/auth/login"),
        ("POST", "/api/v1/auth/employee-login"),
        ("POST", "/api/v1/auth/refresh"),
        ("GET", "/api/v1/auth/setup-status"),
        ("POST", "/api/v1/auth/register-public"),
        ("POST", "/api/v1/auth/display-token/claim"),
        ("POST", "/api/v1/auth/reset-database"),
        ("POST", "/api/v1/shop-floor/kiosk-stations/station-login"),
        ("POST", "/api/v1/webhooks/carriers/{provider}"),
        ("POST", "/api/v1/visitor-logs/station-login"),
        ("POST", "/api/v1/errors/log"),
        ("GET", "/api/v1/errors/health"),
        ("GET", "/api/v1/auth/invites/{token}"),
        ("POST", "/api/v1/auth/invites/{token}/accept"),
    }
)

HTTP_METHODS: Tuple[str, ...] = ("get", "post", "put", "patch", "delete")

JSON_CONTENT_TYPE = "application/json"
MULTIPART_CONTENT_TYPE = "multipart/form-data"
FORM_CONTENT_TYPE = "application/x-www-form-urlencoded"
_BODY_CONTENT_PREFERENCE = (JSON_CONTENT_TYPE, MULTIPART_CONTENT_TYPE, FORM_CONTENT_TYPE)

MAX_DESCRIPTION_CHARS = 600
# Component schemas can reference each other in cycles (BOM trees, nested WO
# responses); the resolver stops at this depth and leaves a described stub.
MAX_REF_DEPTH = 12
_DESTRUCTIVE_WORDS = ("delete", "void", "cancel", "purge", "reset", "hard")
_WRAPPED_BODY_PROPERTY = "body"
_REF_PREFIX = "#/components/schemas/"
_WHITESPACE = re.compile(r"\s+")
# Keywords whose value is a map of NAME -> schema. The names are data -- a body field
# may legitimately be called ``title`` (NCRs, CARs, ECOs, documents, process sheets,
# complaints, QMS clauses and evidence all have one) -- so only the schemas beneath
# them are walked and the keys are kept verbatim.
_SCHEMA_MAP_KEYWORDS = ("properties", "patternProperties", "$defs", "definitions", "dependentSchemas")
# Keywords whose value is opaque data (an example object, an enum of literals), never a
# schema: copied as-is, never walked, so a literal ``{"title": ...}`` inside a default
# survives too.
_OPAQUE_KEYWORDS = ("default", "example", "examples", "const", "enum")


@dataclass(frozen=True)
class ToolAnnotationHints:
    """The MCP ``ToolAnnotations`` bits, derived from the HTTP method and the name."""

    read_only: bool
    destructive: bool
    idempotent: bool
    open_world: bool = False

    def as_dict(self) -> Dict[str, bool]:
        return {
            "read_only_hint": self.read_only,
            "destructive_hint": self.destructive,
            "idempotent_hint": self.idempotent,
            "open_world_hint": self.open_world,
        }


@dataclass
class GeneratedTool:
    """One catalog entry: the MCP-facing tool plus the recipe to rebuild the HTTP call."""

    name: str
    function_name: str
    tag: str
    method: str  # upper-case HTTP method
    path: str  # path template, already prefixed with /api/v1
    summary: str
    description: str
    input_schema: Dict[str, Any]
    hints: ToolAnnotationHints
    path_params: Tuple[str, ...] = ()
    query_params: Tuple[str, ...] = ()
    body_content_type: Optional[str] = None
    # Input-schema property names that are sent in the body (JSON fields, form fields
    # or file fields). ``body_property_map`` translates an input name back to the wire
    # field name where the two differ (a body field renamed ``body_<x>`` because a path
    # or query parameter already owned ``<x>``).
    body_properties: Tuple[str, ...] = ()
    body_property_map: Dict[str, str] = field(default_factory=dict)
    # True when the whole body is one ``body`` property (non-object bodies: a bare
    # array, a free-form dict, an optional model the caller may omit entirely).
    body_wrapped: bool = False
    body_required: bool = False
    # Multipart file fields, by INPUT name. ``file_list_fields`` take a list of files.
    file_fields: Tuple[str, ...] = ()
    file_list_fields: Tuple[str, ...] = ()
    deprecated: bool = False
    operation_id: str = ""
    # EVERY OpenAPI tag on the operation (``tag`` above is only the first, for naming and
    # the description suffix). The read-only deny list is tested against all of them.
    tags: Tuple[str, ...] = ()

    @property
    def key(self) -> Tuple[str, str]:
        return (self.method, self.path)


# --------------------------------------------------------------------------- $ref resolution


def resolve_schema(
    schema: Any,
    components: Mapping[str, Any],
    *,
    depth: int = 0,
    stack: Tuple[str, ...] = (),
) -> Any:
    """Return ``schema`` with every local ``$ref`` inlined.

    MCP clients receive a self-contained ``inputSchema`` per tool; there is no
    ``components`` section to point at. Cycles and runaway depth degrade to a
    described stub rather than raising, because one pathological schema must not
    take the other ~650 tools down with it.
    """
    if isinstance(schema, list):
        return [resolve_schema(item, components, depth=depth, stack=stack) for item in schema]
    if not isinstance(schema, dict):
        return schema

    ref = schema.get("$ref")
    if isinstance(ref, str):
        name = ref[len(_REF_PREFIX) :] if ref.startswith(_REF_PREFIX) else ref
        if name in stack or depth >= MAX_REF_DEPTH:
            return {"description": f"Schema for {name} omitted (recursive reference)."}
        target = components.get(name)
        if target is None:
            return {"description": f"Schema for {name} unavailable."}
        resolved = resolve_schema(target, components, depth=depth + 1, stack=stack + (name,))
        # Sibling keys next to a $ref (description, default) are kept, per JSON Schema 2019+.
        siblings = {key: value for key, value in schema.items() if key != "$ref"}
        if isinstance(resolved, dict):
            merged = dict(resolved)
            merged.update(resolve_schema(siblings, components, depth=depth, stack=stack))
            return merged
        return resolved

    out: Dict[str, Any] = {}
    for key, value in schema.items():
        if key == "title":
            # Pydantic's auto-titles ("Work Order Id") are noise next to the property
            # name. This strips the KEYWORD only: a property NAMED ``title`` lives inside
            # a ``properties`` map and is kept by the branch below.
            continue
        if key in _SCHEMA_MAP_KEYWORDS and isinstance(value, dict):
            out[key] = {
                str(name): resolve_schema(sub_schema, components, depth=depth, stack=stack)
                for name, sub_schema in value.items()
            }
        elif key in _OPAQUE_KEYWORDS:
            out[key] = copy.deepcopy(value)
        else:
            out[key] = resolve_schema(value, components, depth=depth, stack=stack)
    return out


def _non_null_branch(schema: Mapping[str, Any]) -> Optional[Dict[str, Any]]:
    """For ``anyOf/oneOf: [X, {type: null}]`` return X; otherwise None."""
    for combinator in ("anyOf", "oneOf"):
        branches = schema.get(combinator)
        if isinstance(branches, list):
            non_null = [b for b in branches if not (isinstance(b, dict) and b.get("type") == "null")]
            if len(non_null) == 1 and len(non_null) != len(branches) and isinstance(non_null[0], dict):
                return dict(non_null[0])
    return None


def _object_with_properties(schema: Any) -> Tuple[Optional[Dict[str, Any]], bool]:
    """Return ``(object_schema, optional)`` when ``schema`` is (or wraps) a property-bearing object."""
    if not isinstance(schema, dict):
        return None, False
    if isinstance(schema.get("properties"), dict):
        return schema, False
    branch = _non_null_branch(schema)
    if branch is not None and isinstance(branch.get("properties"), dict):
        return branch, True
    return None, False


def _schema_title(schema: Any, components: Mapping[str, Any], *, depth: int = 0) -> Optional[str]:
    """The ``title`` a RAW (unresolved) body schema carries, through a ``$ref`` or an optional wrapper.

    ``resolve_schema`` strips the keyword, so this reads the document's own schema: the
    title on the schema itself (``Cutting Speeds`` on an ``Optional[Dict]`` body,
    ``Operation Order`` on a bare list), else the referenced component's title (or its
    name), else the non-null branch of an ``anyOf`` / ``oneOf``. None when there is none.
    """
    if not isinstance(schema, dict) or depth > MAX_REF_DEPTH:
        return None
    title = schema.get("title")
    if isinstance(title, str) and title.strip():
        return title.strip()
    ref = schema.get("$ref")
    if isinstance(ref, str):
        name = ref[len(_REF_PREFIX) :] if ref.startswith(_REF_PREFIX) else ref
        return _schema_title(components.get(name), components, depth=depth + 1) or name
    branch = _non_null_branch(schema)
    if branch is not None:
        return _schema_title(branch, components, depth=depth + 1)
    return None


def wrapped_body_description(title: Optional[str], existing: Optional[str] = None) -> str:
    """``"The request body (CustomerCreate), sent as-is."`` -- the schema's title says what the dict IS.

    A wrapped body is the one place the tool argument is an opaque ``body``; without the
    title, a body-only tool reads as "a dict". An existing description
    on the schema is kept after the label.
    """
    label = f"The request body ({title}), sent as-is." if title else "The request body, sent as-is."
    text = (existing or "").strip()
    if text and text != label:
        return f"{label} {text}"
    return label


def _file_kind(schema: Any) -> Optional[str]:
    """``"file"`` / ``"file_list"`` / None for a multipart property schema.

    FastAPI 0.136 + pydantic 2.12 emit ``{"type": "string", "contentMediaType":
    "application/octet-stream"}`` for an ``UploadFile``; older generators emitted
    ``format: binary``. Both are recognised.
    """
    if not isinstance(schema, dict):
        return None
    inner = _non_null_branch(schema) or schema
    if inner.get("type") == "string" and (inner.get("format") == "binary" or "contentMediaType" in inner):
        return "file"
    if inner.get("type") == "array" and _file_kind(inner.get("items")) == "file":
        return "file_list"
    return None


def file_argument_schema(description: Optional[str] = None) -> Dict[str, Any]:
    """The MCP-side shape of one uploaded file."""
    return {
        "type": "object",
        "description": description or "A file to upload.",
        "properties": {
            "filename": {"type": "string", "description": "File name as it should reach the server."},
            "content_base64": {"type": "string", "description": "The file bytes, base64-encoded."},
            "content_type": {
                "type": "string",
                "description": "Optional MIME type (defaults to application/octet-stream).",
            },
        },
        "required": ["filename", "content_base64"],
    }


# --------------------------------------------------------------------------- description / hints


def _first_paragraph(text: Optional[str]) -> str:
    if not text:
        return ""
    paragraph = text.strip().split("\n\n", 1)[0]
    return _WHITESPACE.sub(" ", paragraph).strip()


def describe_operation(method: str, path: str, operation: Mapping[str, Any], tag: str) -> str:
    """``"GET /api/v1/x — Summary. First docstring paragraph. [Tag]"``, capped at ~600 chars."""
    summary = _WHITESPACE.sub(" ", (operation.get("summary") or "").strip())
    paragraph = _first_paragraph(operation.get("description"))
    text = f"{method} {path}"
    if summary:
        text += f" — {summary.rstrip('.')}."
    if paragraph and paragraph.lower() != summary.lower():
        text += f" {paragraph}"
    if operation.get("deprecated"):
        text += " (DEPRECATED)"
    suffix = f" [{tag}]"
    budget = MAX_DESCRIPTION_CHARS - len(suffix)
    if len(text) > budget:
        text = text[: budget - 1].rstrip() + "…"
    return text + suffix


def annotation_hints(method: str, function_name: str) -> ToolAnnotationHints:
    lowered = function_name.lower()
    return ToolAnnotationHints(
        read_only=method == "GET",
        destructive=method == "DELETE" or any(word in lowered for word in _DESTRUCTIVE_WORDS),
        idempotent=method in ("GET", "PUT", "DELETE"),
        open_world=False,
    )


# --------------------------------------------------------------------------- building


def _merge_parameters(path_level: Sequence[Any], op_level: Sequence[Any]) -> List[Dict[str, Any]]:
    """Operation-level parameters override path-level ones with the same (name, in)."""
    merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for param in list(path_level) + list(op_level):
        if isinstance(param, dict) and "name" in param and "in" in param:
            merged[(param["name"], param["in"])] = param
    return list(merged.values())


def _free_input_name(wanted: str, taken: Mapping[str, Any]) -> str:
    name = wanted
    while name in taken:
        name = f"body_{name}"
    return name


def build_tool(
    method: str,
    path: str,
    operation: Mapping[str, Any],
    *,
    name: str,
    path_level_parameters: Sequence[Any] = (),
    components: Optional[Mapping[str, Any]] = None,
) -> GeneratedTool:
    """Build one ``GeneratedTool`` from an OpenAPI operation object."""
    components = components or {}
    method = method.upper()
    tags = operation.get("tags") or ["untagged"]
    tag = str(tags[0])
    operation_id = str(operation.get("operationId") or "")
    function_name = function_name_from_operation_id(operation_id, method)

    properties: Dict[str, Any] = {}
    required: List[str] = []
    path_params: List[str] = []
    query_params: List[str] = []

    for param in _merge_parameters(path_level_parameters, operation.get("parameters") or []):
        location = param.get("in")
        if location not in ("path", "query"):
            # Header/cookie parameters (one ETag ``if-none-match`` in this API) are
            # transport concerns the executor never forwards.
            continue
        pname = str(param["name"])
        schema = resolve_schema(param.get("schema") or {}, components)
        if not isinstance(schema, dict):
            schema = {}
        if param.get("description") and "description" not in schema:
            schema["description"] = param["description"]
        properties[pname] = schema
        if location == "path":
            path_params.append(pname)
            required.append(pname)
        else:
            query_params.append(pname)
            if param.get("required"):
                required.append(pname)

    body_content_type: Optional[str] = None
    body_properties: List[str] = []
    body_property_map: Dict[str, str] = {}
    body_wrapped = False
    body_required = False
    file_fields: List[str] = []
    file_list_fields: List[str] = []

    request_body = operation.get("requestBody")
    if isinstance(request_body, dict):
        content = request_body.get("content") or {}
        chosen = next((ct for ct in _BODY_CONTENT_PREFERENCE if ct in content), None)
        if chosen is None and content:
            chosen = next(iter(content))
        if chosen is not None:
            body_content_type = chosen
            body_required = bool(request_body.get("required"))
            raw_schema = (content[chosen] or {}).get("schema") or {}
            body_schema = resolve_schema(raw_schema, components)
            object_schema, optional_body = _object_with_properties(body_schema)
            if object_schema is not None:
                object_required = set(object_schema.get("required") or []) if not optional_body else set()
                for field_name, field_schema in object_schema["properties"].items():
                    input_name = _free_input_name(str(field_name), properties)
                    if input_name != field_name:
                        body_property_map[input_name] = str(field_name)
                    if chosen in (MULTIPART_CONTENT_TYPE, FORM_CONTENT_TYPE):
                        kind = _file_kind(field_schema)
                        if kind == "file":
                            description = field_schema.get("description") if isinstance(field_schema, dict) else None
                            properties[input_name] = file_argument_schema(description)
                            file_fields.append(input_name)
                        elif kind == "file_list":
                            properties[input_name] = {"type": "array", "items": file_argument_schema()}
                            file_list_fields.append(input_name)
                        else:
                            properties[input_name] = field_schema
                    else:
                        properties[input_name] = field_schema
                    body_properties.append(input_name)
                    if field_name in object_required:
                        required.append(input_name)
            else:
                body_wrapped = True
                input_name = _free_input_name(_WRAPPED_BODY_PROPERTY, properties)
                wrapped = body_schema if isinstance(body_schema, dict) else {}
                wrapped = dict(wrapped)
                # The title comes from the RAW schema: resolve_schema stripped the keyword.
                wrapped["description"] = wrapped_body_description(
                    _schema_title(raw_schema, components), wrapped.get("description")
                )
                properties[input_name] = wrapped
                body_properties.append(input_name)
                if body_required and _non_null_branch(body_schema if isinstance(body_schema, dict) else {}) is None:
                    required.append(input_name)

    # ``additionalProperties: false`` so a misspelled argument (``serach``) is a 422 that
    # names it, not a silently dropped filter that hands the caller the UNFILTERED
    # result with ``isError: false``. The executor only ever forwards known
    # properties, so this changes what the caller is TOLD, never what is sent.
    input_schema: Dict[str, Any] = {"type": "object", "properties": properties, "additionalProperties": False}
    if required:
        # Preserve declaration order, drop duplicates.
        input_schema["required"] = list(dict.fromkeys(required))

    return GeneratedTool(
        name=name,
        function_name=function_name,
        tag=tag,
        method=method,
        path=path,
        summary=str(operation.get("summary") or ""),
        description=describe_operation(method, path, operation, tag),
        input_schema=input_schema,
        hints=annotation_hints(method, function_name),
        path_params=tuple(path_params),
        query_params=tuple(query_params),
        body_content_type=body_content_type,
        body_properties=tuple(body_properties),
        body_property_map=body_property_map,
        body_wrapped=body_wrapped,
        body_required=body_required,
        file_fields=tuple(file_fields),
        file_list_fields=tuple(file_list_fields),
        deprecated=bool(operation.get("deprecated")),
        operation_id=operation_id,
        tags=tuple(str(item) for item in tags),
    )


def iter_secured_operations(
    spec: Mapping[str, Any],
    *,
    excluded_tags: Iterable[str] = EXCLUDED_TAGS,
) -> Iterable[Tuple[str, str, Dict[str, Any], List[Any]]]:
    """Yield ``(METHOD, path, operation, path_level_parameters)`` for every catalog candidate.

    An operation is a candidate when it declares ``security`` (a route with no
    security block is a station login, a public claim or a health probe -- none are
    user actions) and none of its tags is excluded.
    """
    excluded = set(excluded_tags)
    for path, path_item in (spec.get("paths") or {}).items():
        if not isinstance(path_item, dict):
            continue
        path_level = path_item.get("parameters") or []
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if not isinstance(operation, dict):
                continue
            if not operation.get("security"):
                continue
            if any(tag in excluded for tag in (operation.get("tags") or [])):
                continue
            yield method.upper(), str(path), operation, list(path_level)


def build_catalog(
    spec: Mapping[str, Any],
    *,
    shadowed: Iterable[Tuple[str, str]] = (),
    excluded_tags: Iterable[str] = EXCLUDED_TAGS,
    excluded_operations: Iterable[Tuple[str, str]] = EXCLUDED_OPERATIONS,
    reserved_names: Iterable[str] = (),
) -> List[GeneratedTool]:
    """Turn an OpenAPI document into the generated tool list, sorted by name.

    ``shadowed`` is the set of ``(METHOD, path)`` pairs a convenience tool replaces;
    their generated twins are dropped so the convenience tool is the only door to
    that route (it is where the DRAFT / demote / name-guard rules live).
    ``excluded_operations`` are dropped with NO replacement (the cutover loaders, AI Accept & apply,
    the export-control and egress kill-switch writes, the Approved Supplier List writes, bulk release).

    Names are assigned over EVERY secured operation BEFORE the shadowed and excluded
    pairs are dropped, so neither ever renames a neighbour: the Routing router's
    ``add_operation`` is ``routing_add_operation`` whether or not the Work Orders twin
    is shadowed, and a generated name is the same on every transport. ``reserved_names``
    (the convenience tools' fixed names) additionally keep any lone generated
    function from taking a bare name a convenience tool owns.
    """
    dropped: Set[Tuple[str, str]] = set(shadowed) | set(excluded_operations)
    components = (spec.get("components") or {}).get("schemas") or {}

    secured: Dict[Tuple[str, str], Tuple[Dict[str, Any], List[Any]]] = {}
    for method, path, operation, path_level in iter_secured_operations(spec, excluded_tags=excluded_tags):
        secured[(method, path)] = (operation, path_level)

    names = assign_tool_names(
        {
            key: (
                function_name_from_operation_id(str(operation.get("operationId") or ""), key[0]),
                str((operation.get("tags") or ["untagged"])[0]),
            )
            for key, (operation, _path_level) in secured.items()
        },
        reserved=reserved_names,
    )

    tools = [
        build_tool(
            method,
            path,
            operation,
            name=names[(method, path)],
            path_level_parameters=path_level,
            components=components,
        )
        for (method, path), (operation, path_level) in secured.items()
        if (method, path) not in dropped
    ]
    for tool in tools:
        withheld = WITHHELD_BODY_FIELDS.get(tool.key)
        if withheld:
            _withhold_body_fields(tool, withheld)
    tools.sort(key=lambda tool: tool.name)
    return tools


def _withhold_body_fields(tool: GeneratedTool, fields: FrozenSet[str]) -> None:
    """Drop ``fields`` (wire names) from ``tool``'s input schema and from what its executor sends."""
    inputs = {name for name in tool.body_properties if tool.body_property_map.get(name, name) in fields}
    if not inputs:
        return
    properties = tool.input_schema.get("properties") or {}
    for name in inputs:
        properties.pop(name, None)
        tool.body_property_map.pop(name, None)
    if "required" in tool.input_schema:
        tool.input_schema["required"] = [name for name in tool.input_schema["required"] if name not in inputs]
        if not tool.input_schema["required"]:
            del tool.input_schema["required"]
    tool.body_properties = tuple(name for name in tool.body_properties if name not in inputs)


def catalog_tags(spec: Mapping[str, Any]) -> Set[str]:
    """Every tag that appears on any operation in the document (for the coverage guard)."""
    tags: Set[str] = set()
    for path_item in (spec.get("paths") or {}).values():
        if not isinstance(path_item, dict):
            continue
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if isinstance(operation, dict):
                tags.update(str(tag) for tag in (operation.get("tags") or []))
    return tags


def iter_operations(spec: Mapping[str, Any]) -> Iterable[Tuple[str, str, Dict[str, Any]]]:
    """Yield ``(METHOD, path, operation)`` for EVERY operation in the document, secured or not."""
    for path, path_item in (spec.get("paths") or {}).items():
        if not isinstance(path_item, dict):
            continue
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if isinstance(operation, dict):
                yield method.upper(), str(path), operation


def uncovered_tags(
    spec: Mapping[str, Any],
    tools: Sequence[GeneratedTool],
    *,
    shadowed: Iterable[Tuple[str, str]] = (),
    excluded_tags: Iterable[str] = EXCLUDED_TAGS,
    convenience_tags: Optional[Iterable[str]] = None,
) -> Set[str]:
    """Tags in the document that NO tool reaches: the "a new router shipped and MCP is blind" guard.

    A tag is covered when a generated tool carries it or when one of its operations
    is in ``shadowed`` (a convenience tool stands in for that route -- ``Global
    Search`` has exactly one operation and it is shadowed). When ``convenience_tags``
    is given (the ``[Tag]`` each convenience description claims), the shadow credit
    is granted ONLY for tags a convenience tool actually claims -- a route added to
    ``SHADOWED_OPERATIONS`` with no convenience tool behind it is then reported, not
    credited. ``excluded_tags`` are the deliberate, named omissions. Anything left
    over is a router whose operations yielded no tool -- typically because none of
    them declares ``security`` -- and the fix is either a ``security`` block on the
    routes or an explicit entry in ``EXCLUDED_TAGS``, never silence.

    This is TAG-granular: a new router under an EXISTING tag cannot be caught here.
    ``unaccounted_operations`` is the route-granular companion that can.
    """
    covered: Set[str] = {tool.tag for tool in tools}
    shadowed_set = set(shadowed)
    claimable = None if convenience_tags is None else set(convenience_tags)
    for method, path, operation in iter_operations(spec):
        if (method, path) in shadowed_set:
            for tag in operation.get("tags") or []:
                if claimable is None or str(tag) in claimable:
                    covered.add(str(tag))
    excluded = set(excluded_tags)
    return {tag for tag in catalog_tags(spec) if tag not in covered and tag not in excluded}


def unaccounted_operations(
    spec: Mapping[str, Any],
    tools: Sequence[GeneratedTool],
    *,
    shadowed: Iterable[Tuple[str, str]] = (),
    excluded_operations: Iterable[Tuple[str, str]] = EXCLUDED_OPERATIONS,
    excluded_tags: Iterable[str] = EXCLUDED_TAGS,
    public_operations: Iterable[Tuple[str, str]] = PUBLIC_OPERATIONS,
) -> Set[Tuple[str, str]]:
    """Every ``(METHOD, path)`` in the document that nothing accounts for -- the route-granular guard.

    An operation is accounted for when it is a generated tool, a shadowed route (a
    convenience tool fronts it), a named excluded operation, a SECURED operation
    under an excluded tag, or a named public (unsecured) operation. An unsecured
    route is never excused by its tag: it must be named in ``public_operations``,
    which is what makes "forgot the ``security`` dependency" a CI failure even under
    a tag that already has tools (sibling routers sharing a tag is the repo pattern:
    ``scrap_reasons`` under Quality, ``work_order_materials`` under Work Orders).
    """
    tool_keys = {tool.key for tool in tools}
    shadowed_set = set(shadowed)
    excluded_ops = set(excluded_operations)
    excluded = set(excluded_tags)
    public = set(public_operations)
    unaccounted: Set[Tuple[str, str]] = set()
    for method, path, operation in iter_operations(spec):
        key = (method, path)
        if key in tool_keys or key in shadowed_set or key in excluded_ops or key in public:
            continue
        if operation.get("security") and any(str(tag) in excluded for tag in (operation.get("tags") or [])):
            continue
        unaccounted.add(key)
    return unaccounted


def catalog_summary(tools: Sequence[GeneratedTool]) -> List[Dict[str, Any]]:
    """The JSON ``--print-catalog`` prints: one compact row per generated tool."""
    return [
        {
            "name": tool.name,
            "method": tool.method,
            "path": tool.path,
            "tag": tool.tag,
            "function": tool.function_name,
            "annotations": tool.hints.as_dict(),
            "deprecated": tool.deprecated,
        }
        for tool in tools
    ]


def deep_copy_schema(schema: Mapping[str, Any]) -> Dict[str, Any]:
    """A defensive copy for callers that hand schemas to a validator that may cache them."""
    return copy.deepcopy(dict(schema))
